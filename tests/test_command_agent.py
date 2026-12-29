"""The local command adapter: protocol, exit status, usage, timeout, stop and environment safety."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.agents import CommandAgent
from plotarmor.interfaces import AgentTool
from plotarmor.schema import AgentVersion, ExitStatus, ModelUsage

VERSION = AgentVersion("command-agent", "1", "synthetic", "scripted")
NOTE_SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}}


def command(code: str, *args: str) -> list[str]:
    return [sys.executable, "-c", code, *args]


def send(event: dict[str, Any]) -> str:
    return f"print(json.dumps({event!r}), flush=True)"


def fixture(body: str) -> list[str]:
    return command("import json, sys, time\nrun = json.loads(sys.stdin.readline())\n" + body)


class CommandAgentTest(unittest.TestCase):
    def test_the_version_and_final_answer_come_from_the_command(self) -> None:
        adapter = CommandAgent(VERSION, fixture(send({"type": "final", "message": "Done."})))
        result = adapter.run("say hello", [], 60_000)
        self.assertIs(adapter.version(), VERSION)
        self.assertEqual(result.agent, VERSION)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, "Done.")
        self.assertIsNone(result.usage)
        self.assertIsNone(result.error)

    def test_the_message_and_tool_descriptions_reach_the_command(self) -> None:
        body = (
            "print(json.dumps({'type': 'final', 'message': json.dumps("
            "{'message': run['message'], 'tools': run['tools']})}))"
        )
        adapter = CommandAgent(VERSION, fixture(body))
        tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, lambda **arguments: {})
        result = adapter.run("check order-1", [tool], 60_000)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        assert result.final_message is not None
        seen = json.loads(result.final_message)
        self.assertEqual(seen["message"], "check order-1")
        self.assertEqual(
            seen["tools"], [{"name": "record_note", "description": "Record one note.", "input_schema": NOTE_SCHEMA}]
        )

    def test_multiple_tool_calls_get_their_own_results_and_errors(self) -> None:
        body = """
def send_event(event):
    print(json.dumps(event), flush=True)
    return json.loads(sys.stdin.readline())
first = send_event({"type": "tool_call", "id": "c1", "name": "record_note", "arguments": {"text": "one"}})
second = send_event({"type": "tool_call", "id": "c2", "name": "record_note", "arguments": {"text": "two"}})
unknown = send_event({"type": "tool_call", "id": "c3", "name": "missing", "arguments": {}})
print(json.dumps({"type": "final", "message": json.dumps([first, second, unknown])}))
"""
        calls: list[dict[str, Any]] = []

        def record_note(**arguments: Any) -> dict[str, Any]:
            calls.append(arguments)
            return {"note_id": f"note-{arguments['text']}"}

        tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
        result = CommandAgent(VERSION, fixture(body)).run("record", [tool], 60_000)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(calls, [{"text": "one"}, {"text": "two"}])
        assert result.final_message is not None
        replies = json.loads(result.final_message)
        self.assertEqual(replies[0], {"type": "tool_result", "id": "c1", "ok": True, "result": {"note_id": "note-one"}})
        self.assertEqual(replies[1], {"type": "tool_result", "id": "c2", "ok": True, "result": {"note_id": "note-two"}})
        self.assertEqual(replies[2]["id"], "c3")
        self.assertFalse(replies[2]["ok"])
        self.assertEqual(replies[2]["error"]["type"], "UnknownTool")

    def test_a_tool_error_reaches_the_command_unchanged(self) -> None:
        body = """
print(json.dumps({"type": "tool_call", "id": "c1", "name": "record_note", "arguments": {"text": "x"}}), flush=True)
reply = json.loads(sys.stdin.readline())
print(json.dumps({"type": "final", "message": reply["error"]["type"] + ": " + reply["error"]["message"]}))
"""

        def fail(**arguments: Any) -> Any:
            raise LookupError("the ledger is closed")

        tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, fail)
        result = CommandAgent(VERSION, fixture(body)).run("fail", [tool], 60_000)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, "LookupError: the ledger is closed")

    def test_reported_usage_and_unknown_cost_are_preserved(self) -> None:
        usage = [
            {"model": "model-one", "input_tokens": 12, "output_tokens": 0, "cost_microusd": None},
            {
                "usage_id": "usage-known",
                "model": "model-two",
                "input_tokens": None,
                "output_tokens": 5,
                "cached_input_tokens": 3,
                "cost_microusd": 7,
                "chose": ["call-1"],
            },
        ]
        result = CommandAgent(
            VERSION, fixture(send({"type": "final", "message": "done", "usage": usage}))
        ).run("go", [], 60_000)
        expected = (
            ModelUsage(
                "usage-1",
                "model-one",
                input_tokens=12,
                output_tokens=0,
                cached_input_tokens=None,
                cost_microusd=None,
            ),
            ModelUsage(
                "usage-known",
                "model-two",
                input_tokens=None,
                output_tokens=5,
                cached_input_tokens=3,
                cost_microusd=7,
                chose=("call-1",),
            ),
        )
        self.assertEqual(result.usage, expected)
        assert result.usage is not None
        self.assertIsNone(result.usage[0].cost_microusd)

    def test_null_or_absent_usage_stays_unknown(self) -> None:
        for body in (
            send({"type": "final", "message": "done", "usage": None}),
            send({"type": "final", "message": "done"}),
        ):
            with self.subTest(body):
                result = CommandAgent(VERSION, fixture(body)).run("go", [], 60_000)
                self.assertIs(result.status, ExitStatus.COMPLETED)
                self.assertIsNone(result.usage)

    def test_a_nonzero_exit_status_is_a_failed_result(self) -> None:
        body = """
print(json.dumps({"type": "final", "message": "too late"}))
sys.exit(7)
"""
        result = CommandAgent(VERSION, fixture(body)).run("go", [], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        self.assertIsNone(result.final_message)
        self.assertIsNotNone(result.error)
        assert result.error is not None
        self.assertEqual(result.error.code, "exit_status")
        self.assertIn("7", result.error.message)

    def test_an_exit_without_a_final_result_is_malformed(self) -> None:
        result = CommandAgent(VERSION, fixture("pass")).run("go", [], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        assert result.error is not None
        self.assertEqual(result.error.code, "malformed_result")

    def test_malformed_results_fail_without_an_exception(self) -> None:
        bodies = {
            "not_json": 'print("not json")',
            "not_object": 'print(json.dumps([1, 2]))',
            "missing_message": send({"type": "final"}),
            "bad_usage": send({"type": "final", "message": "ok", "usage": {"model": "m"}}),
            "bad_count": send(
                {"type": "final", "message": "ok", "usage": [{"model": "m", "input_tokens": True}]}
            ),
            "unknown_event": send({"type": "other"}),
            "missing_error_code": send({"type": "error", "message": "failed"}),
            "blank_error_code": send({"type": "error", "code": "  ", "message": "failed"}),
            "blank_error_message": send({"type": "error", "code": "RuntimeError", "message": "  "}),
            "bad_tool_call": send(
                {"type": "tool_call", "id": "c1", "name": "record_note", "arguments": []}
            ),
            "after_final": send({"type": "final", "message": "first"})
            + "\nprint(json.dumps({'type': 'final', 'message': 'second'}))",
            "empty_final": send({"type": "final", "message": ""}),
            "blank_final": send({"type": "final", "message": "   "}),
            "invalid_unicode": (
                "print('{\"type\":\"final\",\"message\":\"\\\\ud800\"}', flush=True)"
            ),
            "deep_nesting": (
                "print('{\"type\":\"final\",\"message\":' + '[' * 10000 + ']' * 10000 + '}', flush=True)"
            ),
        }
        for name, body in bodies.items():
            with self.subTest(name):
                result = CommandAgent(VERSION, fixture(body)).run("go", [], 60_000)
                self.assertIs(result.status, ExitStatus.FAILED)
                self.assertIsNone(result.final_message)
                self.assertIsNotNone(result.error)
                assert result.error is not None
                self.assertEqual(result.error.code, "malformed_result")

    def test_an_unstartable_command_is_a_failed_result(self) -> None:
        adapter = CommandAgent(VERSION, ["/nonexistent/plotarmor-command-025"])
        result = adapter.run("go", [], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        assert result.error is not None
        self.assertEqual(result.error.code, "start_failed")

    def test_a_string_command_is_refused_and_no_shell_runs(self) -> None:
        with self.assertRaises(TypeError):
            CommandAgent(VERSION, "echo hello")
        with self.assertRaises(ValueError):
            CommandAgent(VERSION, [])

    def test_only_safe_environment_variables_are_passed(self) -> None:
        marker = "PLOTARMOR_TEST_SECRET"
        body = "print(json.dumps({'type': 'final', 'message': json.dumps(sorted(os.environ))}))"
        code = "import json, os, sys\nrun = json.loads(sys.stdin.readline())\n" + body
        with mock.patch.dict(os.environ, {marker: "synthetic-secret", "TZ": "UTC"}):
            result = CommandAgent(VERSION, command(code)).run("go", [], 60_000)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        assert result.final_message is not None
        names = set(json.loads(result.final_message))
        self.assertNotIn(marker, names)
        self.assertIn("PATH", names)
        self.assertIn("TZ", names)

    def test_an_expired_deadline_does_not_start_the_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "ran"
            code = f"import sys\nopen({str(marker)!r}, 'w').write('yes')\n"
            result = CommandAgent(VERSION, command(code)).run("go", [], -1)
            self.assertIs(result.status, ExitStatus.TIMED_OUT)
            self.assertIsNone(result.final_message)
            self.assertFalse(marker.exists())

    def test_a_timeout_kills_the_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "pid"
            code = (
                "import json, os, sys, time\n"
                "run = json.loads(sys.stdin.readline())\n"
                f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
                "time.sleep(30)\n"
            )
            result = CommandAgent(VERSION, command(code)).run("go", [], 300)
            self.assertIs(result.status, ExitStatus.TIMED_OUT)
            self.assertIsNone(result.final_message)
            self.assertTrue(pid_file.exists())
            _assert_dead(int(pid_file.read_text(encoding="utf-8")))

    def test_stop_ends_a_running_command_and_cleans_it_up(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "pid"
            body = (
                "import os\n"
                f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
                'print(json.dumps({"type": "tool_call", "id": "1", "name": "record_note", "arguments": {"step": 1}}), flush=True)\n'
                "json.loads(sys.stdin.readline())\n"
                'print(json.dumps({"type": "tool_call", "id": "2", "name": "record_note", "arguments": {"step": 2}}), flush=True)\n'
                "json.loads(sys.stdin.readline())\n"
                'print(json.dumps({"type": "final", "message": "done"}))\n'
            )
            adapter = CommandAgent(VERSION, fixture(body))
            started = threading.Event()
            release = threading.Event()
            calls: list[int] = []

            def record_note(step: int) -> dict[str, Any]:
                calls.append(step)
                if step == 1:
                    started.set()
                    release.wait(5)
                return {"step": step}

            tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
            finished: list[Any] = []

            def work() -> None:
                try:
                    finished.append(adapter.run("go", [tool], 60_000))
                except BaseException as error:  # noqa: BLE001 - the worker must report failures to the test
                    finished.append(error)

            worker = threading.Thread(target=work, daemon=True)
            worker.start()
            try:
                self.assertTrue(started.wait(5), "the first tool call did not start")
                adapter.stop()
            finally:
                release.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(finished), 1)
            result = finished[0]
            self.assertIs(result.status, ExitStatus.STOPPED)
            self.assertIsNone(result.final_message)
            self.assertEqual(calls, [1])
            self.assertTrue(pid_file.exists())
            _assert_dead(int(pid_file.read_text(encoding="utf-8")))

    def test_a_completed_command_cleans_up_its_descendants(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            child_pid_file = Path(directory) / "child-pid"
            body = (
                "import subprocess\n"
                "child = subprocess.Popen(\n"
                "    [sys.executable, '-c', 'import time; time.sleep(60)'],\n"
                "    stdin=subprocess.DEVNULL,\n"
                "    stdout=subprocess.DEVNULL,\n"
                "    stderr=subprocess.DEVNULL,\n"
                ")\n"
                f"open({str(child_pid_file)!r}, 'w').write(str(child.pid))\n"
                + send({"type": "final", "message": "done"})
            )
            result = CommandAgent(VERSION, fixture(body)).run("go", [], 60_000)
            child_pid = int(child_pid_file.read_text(encoding="utf-8"))
            try:
                self.assertIs(result.status, ExitStatus.COMPLETED)
                self.assertEqual(result.final_message, "done")
                _assert_dead(child_pid)
            finally:
                _kill_if_alive(child_pid)

    def test_a_deadline_during_a_tool_call_returns_without_waiting_or_retrying(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "pid"
            body = (
                "import os\n"
                f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
                'print(json.dumps({"type": "tool_call", "id": "c1", "name": "record_note", "arguments": {"step": 1}}), flush=True)\n'
                "json.loads(sys.stdin.readline())\n"
                'print(json.dumps({"type": "final", "message": "done"}))\n'
            )
            started = threading.Event()
            release = threading.Event()
            tool_finished = threading.Event()
            calls: list[int] = []

            def record_note(step: int) -> dict[str, Any]:
                calls.append(step)
                started.set()
                release.wait(30)
                tool_finished.set()
                return {"step": step}

            tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
            adapter = CommandAgent(VERSION, fixture(body))
            finished: list[Any] = []

            def work() -> None:
                try:
                    finished.append(adapter.run("go", [tool], 1_000))
                except BaseException as error:  # noqa: BLE001 - the worker must report failures to the test
                    finished.append(error)

            worker = threading.Thread(target=work, daemon=True)
            worker.start()
            try:
                self.assertTrue(started.wait(5), "the tool call did not start")
                worker.join(4)
                self.assertFalse(worker.is_alive(), "the run waited for a tool call after the deadline")
            finally:
                release.set()
                self.assertTrue(tool_finished.wait(5), "the tool call did not finish after release")
                worker.join(5)
            self.assertEqual(len(finished), 1)
            result = finished[0]
            self.assertIs(result.status, ExitStatus.TIMED_OUT)
            self.assertIsNone(result.final_message)
            self.assertEqual(calls, [1])
            self.assertTrue(pid_file.exists())
            _assert_dead(int(pid_file.read_text(encoding="utf-8")))

    def test_invalid_json_constants_do_not_reach_a_tool(self) -> None:
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant):
                calls: list[dict[str, Any]] = []

                def record_note(**arguments: Any) -> dict[str, Any]:
                    calls.append(arguments)
                    return {}

                tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
                line = (
                    '{"type":"tool_call","id":"c1","name":"record_note",'
                    f'"arguments":{{"text":{constant}}}}}'
                )
                body = f"print({line!r}, flush=True)"
                result = CommandAgent(VERSION, fixture(body)).run("go", [tool], 60_000)
                self.assertIs(result.status, ExitStatus.FAILED)
                assert result.error is not None
                self.assertEqual(result.error.code, "malformed_result")
                self.assertEqual(calls, [])

    def test_tool_calls_keep_the_armor_run_context(self) -> None:
        from plotarmor.runtime import Armor
        from tests.runtime_support import MemoryEvents

        armor = Armor("command-agent", "1", events=MemoryEvents())

        def record_note(text: str) -> dict[str, str]:
            return {"text": text}

        wrapped = armor.tool(record_note, side_effect="read")
        tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, wrapped)
        body = (
            'print(json.dumps({"type": "tool_call", "id": "c1", "name": "record_note", "arguments": {"text": "x"}}), flush=True)\n'
            "reply = json.loads(sys.stdin.readline())\n"
            'print(json.dumps({"type": "final", "message": json.dumps(reply)}))\n'
        )
        with armor.run() as run:
            result = CommandAgent(VERSION, fixture(body)).run("go", [tool], 60_000)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        assert result.final_message is not None
        self.assertTrue(json.loads(result.final_message)["ok"])
        kinds = [event.body.kind for event in armor.read(run.id)]
        self.assertIn("tool_call", kinds)
        self.assertIn("tool_result", kinds)

    def test_a_command_that_does_not_read_input_cannot_block_the_deadline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "pid"
            code = (
                "import os, time\n"
                f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
                "time.sleep(2)\n"
            )
            started = time.monotonic()
            result = CommandAgent(VERSION, command(code)).run("x" * (256 * 1024), [], 300)
            elapsed = time.monotonic() - started
            self.assertIs(result.status, ExitStatus.TIMED_OUT)
            self.assertLess(elapsed, 1.5)
            self.assertTrue(pid_file.exists())
            _assert_dead(int(pid_file.read_text(encoding="utf-8")))

    def test_output_queued_after_final_is_malformed(self) -> None:
        body = (
            'print(json.dumps({"type": "tool_call", "id": "c1", "name": "record_note", "arguments": {}}), flush=True)\n'
            'print(json.dumps({"type": "final", "message": "first"}), flush=True)\n'
            'print(json.dumps({"type": "final", "message": "second"}), flush=True)\n'
        )

        def record_note(**arguments: Any) -> dict[str, Any]:
            time.sleep(0.25)
            return {}

        tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
        result = CommandAgent(VERSION, fixture(body)).run("go", [tool], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        self.assertIsNone(result.final_message)
        assert result.error is not None
        self.assertEqual(result.error.code, "malformed_result")

    def test_a_nonzero_exit_is_reported_when_a_descendant_holds_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            child_pid_file = Path(directory) / "child-pid"
            body = (
                "import subprocess\n"
                "child = subprocess.Popen(\n"
                "    [sys.executable, '-c', 'import time; time.sleep(60)'],\n"
                "    stdin=subprocess.DEVNULL,\n"
                ")\n"
                f"open({str(child_pid_file)!r}, 'w').write(str(child.pid))\n"
                "sys.exit(7)\n"
            )
            result = CommandAgent(VERSION, fixture(body)).run("go", [], 2_000)
            child_pid = int(child_pid_file.read_text(encoding="utf-8"))
            try:
                self.assertIs(result.status, ExitStatus.FAILED)
                self.assertIsNone(result.final_message)
                assert result.error is not None
                self.assertEqual(result.error.code, "exit_status")
                self.assertIn("7", result.error.message)
                _assert_dead(child_pid)
            finally:
                _kill_if_alive(child_pid)

    def test_reported_usage_is_kept_when_the_deadline_expires(self) -> None:
        usage = [{"model": "model-one", "input_tokens": 3, "output_tokens": 4, "cost_microusd": 5}]
        body = send({"type": "final", "message": "done", "usage": usage}) + "\ntime.sleep(30)\n"
        result = CommandAgent(VERSION, fixture(body)).run("go", [], 300)
        self.assertIs(result.status, ExitStatus.TIMED_OUT)
        self.assertIsNone(result.final_message)
        self.assertEqual(
            result.usage,
            (
                ModelUsage(
                    "usage-1",
                    "model-one",
                    input_tokens=3,
                    output_tokens=4,
                    cached_input_tokens=None,
                    cost_microusd=5,
                ),
            ),
        )

    def test_a_stop_before_the_run_ends_that_run_and_only_that_one(self) -> None:
        """Who stops from another thread cannot know whether the run has begun."""
        adapter = CommandAgent(VERSION, fixture(send({"type": "final", "message": "again"})))
        adapter.stop()
        adapter.stop()
        self.assertIs(adapter.run("go", [], 60_000).status, ExitStatus.STOPPED)
        result = adapter.run("go", [], 60_000)
        self.assertIs(result.status, ExitStatus.COMPLETED)
        self.assertEqual(result.final_message, "again")

    def test_invalid_json_whitespace_does_not_reach_a_tool_or_pass(self) -> None:
        cases = {
            "before_tool_call": (
                "print(chr(12) + json.dumps({'type': 'tool_call', 'id': 'c1', "
                "'name': 'record_note', 'arguments': {}}), flush=True)\n"
                "sys.stdin.readline()\n"
                + send({"type": "final", "message": "done"})
            ),
            "before_final": (
                "print(chr(12) + json.dumps({'type': 'final', 'message': 'done'}), flush=True)"
            ),
        }
        for name, body in cases.items():
            with self.subTest(name):
                calls: list[dict[str, Any]] = []

                def record_note(**arguments: Any) -> dict[str, Any]:
                    calls.append(arguments)
                    return {}

                tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
                result = CommandAgent(VERSION, fixture(body)).run("go", [tool], 60_000)
                self.assertIs(result.status, ExitStatus.FAILED)
                self.assertIsNone(result.final_message)
                assert result.error is not None
                self.assertEqual(result.error.code, "malformed_result")
                self.assertEqual(calls, [])

    def test_output_after_final_is_malformed_when_a_descendant_holds_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            child_pid_file = Path(directory) / "child-pid"
            body = (
                "import subprocess\n"
                "child = subprocess.Popen(\n"
                "    [sys.executable, '-c', 'import time; time.sleep(60)'],\n"
                "    stdin=subprocess.DEVNULL,\n"
                "    stdout=sys.stdout,\n"
                "    stderr=subprocess.DEVNULL,\n"
                ")\n"
                f"open({str(child_pid_file)!r}, 'w').write(str(child.pid))\n"
                "sys.stdout.write(json.dumps({'type': 'final', 'message': 'first'}) + '\\n')\n"
                "sys.stdout.write(json.dumps({'type': 'final', 'message': 'second'}))\n"
                "sys.stdout.flush()\n"
            )
            result = CommandAgent(VERSION, fixture(body)).run("go", [], 5_000)
            child_pid = int(child_pid_file.read_text(encoding="utf-8"))
            try:
                self.assertIs(result.status, ExitStatus.FAILED)
                self.assertIsNone(result.final_message)
                assert result.error is not None
                self.assertEqual(result.error.code, "malformed_result")
                _assert_dead(child_pid)
            finally:
                _kill_if_alive(child_pid)

    def test_reported_usage_is_kept_when_a_tool_call_blocks_past_the_deadline(self) -> None:
        usage = [{"model": "model-one", "input_tokens": 3, "output_tokens": 4, "cost_microusd": 5}]
        events = [
            {"type": "tool_call", "id": "c1", "name": "record_note", "arguments": {}},
            {"type": "final", "message": "done", "usage": usage},
        ]
        body = (
            f"events = {events!r}\n"
            "for event in events:\n"
            "    sys.stdout.write(json.dumps(event) + '\\n')\n"
            "sys.stdout.flush()\n"
            "time.sleep(30)\n"
        )
        started = threading.Event()
        release = threading.Event()
        calls: list[dict[str, Any]] = []

        def record_note(**arguments: Any) -> dict[str, Any]:
            calls.append(arguments)
            started.set()
            release.wait(30)
            return {}

        tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
        try:
            result = CommandAgent(VERSION, fixture(body)).run("go", [tool], 1_000)
        finally:
            release.set()
        self.assertTrue(started.is_set(), "the tool call did not start")
        self.assertEqual(calls, [{}])
        self.assertIs(result.status, ExitStatus.TIMED_OUT)
        self.assertIsNone(result.final_message)
        self.assertEqual(
            result.usage,
            (
                ModelUsage(
                    "usage-1",
                    "model-one",
                    input_tokens=3,
                    output_tokens=4,
                    cached_input_tokens=None,
                    cost_microusd=5,
                ),
            ),
        )

    def test_a_nonzero_exit_is_reported_when_a_descendant_holds_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            child_pid_file = Path(directory) / "child-pid"
            code = (
                "import subprocess, sys\n"
                "child = subprocess.Popen(\n"
                "    [sys.executable, '-c', 'import time; time.sleep(60)'],\n"
                "    stdin=sys.stdin,\n"
                "    stdout=subprocess.DEVNULL,\n"
                "    stderr=subprocess.DEVNULL,\n"
                ")\n"
                f"open({str(child_pid_file)!r}, 'w').write(str(child.pid))\n"
                "sys.exit(7)\n"
            )
            result = CommandAgent(VERSION, command(code)).run("x" * (256 * 1024), [], 2_000)
            child_pid = int(child_pid_file.read_text(encoding="utf-8"))
            try:
                self.assertIs(result.status, ExitStatus.FAILED)
                self.assertIsNone(result.final_message)
                assert result.error is not None
                self.assertEqual(result.error.code, "exit_status")
                self.assertIn("7", result.error.message)
                _assert_dead(child_pid)
            finally:
                _kill_if_alive(child_pid)

    def test_queued_tool_calls_run_and_undelivered_results_fail(self) -> None:
        body = (
            'print(json.dumps({"type": "tool_call", "id": "c1", "name": "record_note", "arguments": {"step": 1}}), flush=True)\n'
            'print(json.dumps({"type": "tool_call", "id": "c2", "name": "record_note", "arguments": {"step": 2}}), flush=True)\n'
            'print(json.dumps({"type": "final", "message": "done"}), flush=True)\n'
        )
        calls: list[int] = []

        def record_note(step: int) -> dict[str, int]:
            calls.append(step)
            if step == 1:
                time.sleep(0.25)
            return {"step": step}

        tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
        result = CommandAgent(VERSION, fixture(body)).run("go", [tool], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        self.assertIsNone(result.final_message)
        self.assertEqual(calls, [1, 2])
        assert result.error is not None
        self.assertEqual(result.error.code, "malformed_result")

    def test_a_failed_tool_result_write_is_not_reported_as_completed(self) -> None:
        body = (
            "import os\n"
            "os.close(0)\n"
            'print(json.dumps({"type": "tool_call", "id": "c1", "name": "record_note", "arguments": {"step": 1}}), flush=True)\n'
            "time.sleep(0.5)\n"
            'print(json.dumps({"type": "final", "message": "done"}), flush=True)\n'
        )
        calls: list[dict[str, Any]] = []

        def record_note(**arguments: Any) -> dict[str, Any]:
            calls.append(arguments)
            return {}

        tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
        result = CommandAgent(VERSION, fixture(body)).run("go", [tool], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        self.assertIsNone(result.final_message)
        self.assertEqual(calls, [{"step": 1}])
        assert result.error is not None
        self.assertEqual(result.error.code, "malformed_result")

    def test_invalid_tool_argument_values_do_not_reach_a_tool(self) -> None:
        lines = {
            "infinite_number": '{"type":"tool_call","id":"c1","name":"record_note","arguments":{"x":1e400}}',
            "lone_surrogate": '{"type":"tool_call","id":"c1","name":"record_note","arguments":{"x":"\\ud800"}}',
        }
        for name, line in lines.items():
            with self.subTest(name):
                calls: list[dict[str, Any]] = []

                def record_note(**arguments: Any) -> dict[str, Any]:
                    calls.append(arguments)
                    return {}

                tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
                body = f"print({line!r}, flush=True)"
                result = CommandAgent(VERSION, fixture(body)).run("go", [tool], 60_000)
                self.assertIs(result.status, ExitStatus.FAILED)
                self.assertIsNone(result.final_message)
                assert result.error is not None
                self.assertEqual(result.error.code, "malformed_result")
                self.assertEqual(calls, [])

    def test_an_invalid_executable_path_is_a_failed_start(self) -> None:
        adapter = CommandAgent(VERSION, ["bad\x00path"])
        result = adapter.run("go", [], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        self.assertIsNone(result.final_message)
        assert result.error is not None
        self.assertEqual(result.error.code, "start_failed")

    def test_an_error_event_reports_the_agent_fault_without_stderr(self) -> None:
        body = (
            'print("synthetic-secret-value", file=sys.stderr, flush=True)\n'
            + send({"type": "error", "code": "RuntimeError", "message": "scripted failure"})
        )
        result = CommandAgent(VERSION, fixture(body)).run("go", [], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        self.assertIsNone(result.final_message)
        self.assertIsNone(result.usage)
        assert result.error is not None
        self.assertEqual(result.error.code, "RuntimeError")
        self.assertEqual(result.error.message, "scripted failure")
        self.assertNotIn("synthetic-secret-value", result.error.message)

    def test_stderr_is_not_exposed_when_the_command_fails(self) -> None:
        body = (
            'print("synthetic-secret-value", file=sys.stderr, flush=True)\n'
            "sys.exit(3)\n"
        )
        result = CommandAgent(VERSION, fixture(body)).run("go", [], 60_000)
        self.assertIs(result.status, ExitStatus.FAILED)
        assert result.error is not None
        self.assertEqual(result.error.code, "exit_status")
        self.assertIn("3", result.error.message)
        self.assertNotIn("synthetic-secret-value", result.error.message)

    def test_nonzero_exit_is_preserved_when_descendant_cleanup_exceeds_deadline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            child_pid_file = Path(directory) / "child-pid"
            ready_file = Path(directory) / "ready"
            descendant = (
                "import signal, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                f"open({str(ready_file)!r}, 'w').write('ready')\n"
                "time.sleep(60)\n"
            )
            body = (
                "import os, subprocess\n"
                "child = subprocess.Popen(\n"
                f"    [sys.executable, '-c', {descendant!r}],\n"
                "    stdin=subprocess.DEVNULL,\n"
                "    stdout=sys.stdout,\n"
                "    stderr=subprocess.DEVNULL,\n"
                ")\n"
                f"open({str(child_pid_file)!r}, 'w').write(str(child.pid))\n"
                "deadline = time.monotonic() + 5\n"
                f"while not os.path.exists({str(ready_file)!r}) and time.monotonic() < deadline:\n"
                "    time.sleep(0.01)\n"
                + send({"type": "final", "message": "too late"})
                + "\nsys.exit(7)\n"
            )
            result = CommandAgent(VERSION, fixture(body)).run("go", [], 300)
            child_pid = int(child_pid_file.read_text(encoding="utf-8"))
            try:
                self.assertIs(result.status, ExitStatus.FAILED)
                self.assertIsNone(result.final_message)
                assert result.error is not None
                self.assertEqual(result.error.code, "exit_status")
                self.assertIn("7", result.error.message)
                _assert_dead(child_pid)
            finally:
                _kill_if_alive(child_pid)

    def test_stop_is_not_overridden_by_a_command_that_exits_zero_after_final(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "eof"
            body = (
                "import signal\n"
                "signal.signal(signal.SIGTERM, lambda *arguments: sys.exit(0))\n"
                + send({"type": "final", "message": "done"})
                + "\nsys.stdin.read()\n"
                f"open({str(marker)!r}, 'w').write('eof')\n"
                "time.sleep(30)\n"
            )
            adapter = CommandAgent(VERSION, fixture(body))
            finished: list[Any] = []

            def work() -> None:
                try:
                    finished.append(adapter.run("go", [], 60_000))
                except BaseException as error:  # noqa: BLE001 - the worker must report failures to the test
                    finished.append(error)

            worker = threading.Thread(target=work, daemon=True)
            worker.start()
            try:
                deadline = time.monotonic() + 5
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(marker.exists(), "the command did not reach stdin EOF after final")
                adapter.stop()
            finally:
                if worker.is_alive():
                    adapter.stop()
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(finished), 1)
            result = finished[0]
            self.assertIs(result.status, ExitStatus.STOPPED)
            self.assertIsNone(result.final_message)


def _assert_dead(pid: int) -> None:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return
    raise AssertionError(f"process {pid} is still alive")


def _kill_if_alive(pid: int) -> None:
    try:
        os.kill(pid, 9)
    except ProcessLookupError:
        pass


if __name__ == "__main__":
    unittest.main()
