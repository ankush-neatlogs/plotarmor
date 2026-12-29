"""Somebody else's chat loop on a server that speaks only the Responses API. No real model."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from measurements.responses_bridge import CapReached, ChatClient, KeyCameBack, Ledger, ProviderError
from plotarmor.models.keys import without_key
from tests.key_forms import forms
from tests.test_models_responses import KEY, Provider, call, events, message, refuse, stream, wire

TOOLS = [{"type": "function", "function": {"name": "look_up", "description": "Look up", "parameters": {"type": "object"}}}]
HI = [{"role": "user", "content": "Hi"}]


class BridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "spent.jsonl"
        self.provider = Provider()
        thread = threading.Thread(target=self.provider.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.provider.server_close)
        self.addCleanup(self.provider.shutdown)
        patch = mock.patch.dict(os.environ, {"OPENAI_API_KEY": KEY})
        patch.start()
        self.addCleanup(patch.stop)

    def client(self, cap: float = 100.0) -> ChatClient:
        # One dollar for each token, and an answer has at most 50.
        ledger = Ledger(self.path, cap, 1e6, 1e6, 50, model="m-1")
        return ChatClient(ledger, base_url=f"http://127.0.0.1:{self.provider.server_port}/v1", api_key="unused")

    def ask(self, client: ChatClient, messages: list[Any] = HI) -> Any:
        extra = {"reasoning": {"effort": "none"}, "max_tokens": 4096}
        return client.chat.completions.create(
            model="m-1", messages=messages, tools=[], tool_choice="auto", extra_body=extra
        )

    def test_all_run_limit_counts_settled_use_in_other_ledgers(self) -> None:
        first = Ledger(self.path, 100, 1_000_000, 1_000_000, 1, model="m-1")
        held = first.hold(1)
        first.settle(held, None)
        other = self.path.with_name("other.jsonl")
        second = Ledger(other, 100, 1_000_000, 1_000_000, 1, model="m-1", all_limit_usd=3, all_ledger_paths=(self.path, other))
        with self.assertRaisesRegex(CapReached, "all-run limit"):
            second.hold(1)

    def test_a_turn_with_tools_there_and_back(self) -> None:
        self.provider.answers[:] = [
            stream(wire(events(message("Let me see."), call("a", '{"id": 1}'), call("b", '{"id": 2}')))),
            stream(wire(events(message("Done.")))),
        ]
        client = self.client(cap=1e9)
        first = client.chat.completions.create(
            model="m-1", messages=HI, tools=TOOLS, extra_body={"reasoning": {"effort": "none"}}
        )
        said = first.choices[0].message
        self.assertEqual(
            [(c.id, c.function.name, json.loads(c.function.arguments)) for c in said.tool_calls],
            [("a", "look_up", {"id": 1}), ("b", "look_up", {"id": 2})],
        )
        self.assertEqual(
            (
                first.usage.prompt_tokens,
                first.usage.completion_tokens,
                first.usage.completion_tokens_details.reasoning_tokens,
            ),
            (90, 40, 25),
        )
        calls = [
            {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
            for c in said.tool_calls
        ]
        results = [{"role": "tool", "tool_call_id": c.id, "content": "one"} for c in said.tool_calls]
        last = self.ask(client, [*HI, {"role": "assistant", "content": said.content, "tool_calls": calls}, *results])
        self.assertEqual((last.choices[0].message.content, last.choices[0].message.tool_calls), ("Done.", None))
        body = self.provider.seen[1][2]
        self.assertEqual(
            [i["type"] for i in body["input"]],
            ["message", "message", "function_call", "function_call", "function_call_output", "function_call_output"],
        )
        self.assertEqual((body["reasoning"], "max_tokens" in body), ({"effort": "none"}, False))

    def test_a_failed_request_counts_in_full_and_keeps_its_status(self) -> None:
        self.provider.answers[:] = [refuse(502), stream(wire(events(message("ok"))))]
        client = self.client(cap=1e9)
        with self.assertRaises(ProviderError) as caught:
            self.ask(client)
        self.assertEqual(caught.exception.status_code, 502)
        failed = client._ledger.spent
        self.assertGreater(failed, 50)
        self.ask(client)
        self.assertEqual(client._ledger.spent, failed + 130)
        self.assertEqual(self.client(cap=1e9)._ledger.spent, failed + 130)  # read again from the file
        self.assertNotIn(KEY, self.path.read_text())

    def test_a_key_split_across_content_and_argument_parts_stops_the_run(self) -> None:
        half = len(KEY) // 2
        for item in (
            {
                "type": "message",
                "content": [{"type": "output_text", "text": KEY[:half]}, {"type": "output_text", "text": KEY[half:]}],
            },
            {"type": "function_call", "call_id": "c", "name": "pay", "arguments": [KEY[:half], KEY[half:]]},
        ):
            with self.subTest(item=item):
                self.path.unlink(missing_ok=True)
                self.provider.seen.clear()
                self.provider.answers[:] = [stream(wire(events(item)))]
                client = self.client(cap=1e9)
                with self.assertRaisesRegex(KeyCameBack, "sent our API key back in an answer"):
                    self.ask(client)
                self.assertEqual(len(self.provider.seen), 1)
                self.assertNotIn(KEY, self.path.read_text())

    def test_an_answer_or_an_error_with_the_key_is_not_passed_on_and_nothing_more_is_sent(self) -> None:
        for name, form in forms(KEY).items():
            form = json.loads(f'"{form}"')
            called = {"type": "function_call", "call_id": "c", "name": "pay", "arguments": json.dumps({"note": form})}
            failed = {"type": "error", "code": "server_error", "message": f"broke {form}"}
            for where, send in (
                ("an answer", stream(wire(events(message(f"It is {form}."))))),
                ("an answer", stream(wire(events(called)))),
                ("an answer", stream(wire(events(message("ok"), id=form)))),
                ("an error", stream(wire([failed]))),
                ("an error", refuse(500, f"bad {form}")),
                ("an error", refuse(401, f"bad {form}")),
            ):
                with self.subTest(form=name, where=where):
                    self.path.unlink(missing_ok=True)
                    self.provider.seen.clear()
                    self.provider.answers[:] = [send]
                    client = self.client(cap=1e9)
                    # The benchmark makes a client for each run, and they share the ledger.
                    for again in (client, ChatClient(client._ledger, client._base_url)):
                        with self.assertRaisesRegex(KeyCameBack, f"sent our API key back in {where}") as caught:
                            self.ask(again)
                        self.assertNotIn(form, str(caught.exception))
                    self.assertEqual(len(self.provider.seen), 1)
                    ledger = self.path.read_text()
                    self.assertIn(f"the key came back in {where}", ledger)
                    self.assertNotIn(form, ledger)
                    self.assertFalse(without_key(KEY, ledger)[1])
                    self.assertGreater(client._ledger.spent, 130)  # the whole reservation

    def test_ambiguous_provider_fields_do_not_reduce_the_reservation(self) -> None:
        response = wire(events(message("done")))
        altered = response.replace(b'"model": "m-1"', b'"model": "wrong", "model": "m-1"')
        self.assertNotEqual(altered, response)
        self.provider.answers[:] = [stream(altered)]
        with self.assertRaises(ProviderError):
            self.ask(self.client(cap=1000))
        reserve, settle = map(json.loads, self.path.read_text().splitlines())
        self.assertFalse(settle["known"])
        self.assertEqual(settle["usd"], reserve["usd"])

    def test_response_must_be_an_object_not_a_list_of_pairs(self) -> None:
        usage = {"input_tokens": 0, "output_tokens": 0}
        for pairs in (
            [["model", "wrong"], ["model", "m-1"], ["usage", usage]],
            [["model", "m-1"], ["usage", {"input_tokens": 99999}], ["usage", usage]],
        ):
            with self.subTest(pairs=pairs):
                frame = {"type": "response.completed", "response": pairs}
                self.provider.answers[:] = [stream(wire([frame]))]
                with self.assertRaises(ProviderError):
                    self.ask(self.client(cap=1000))
                reserve, settle = map(json.loads, self.path.read_text().splitlines()[-2:])
                self.assertFalse(settle["known"])
                self.assertEqual(settle["usd"], reserve["usd"])

    def test_no_request_that_could_pass_the_cap(self) -> None:
        client = self.client(cap=40)
        with self.assertRaises(CapReached):
            self.ask(client)
        self.assertEqual(self.provider.seen, [])
        self.assertFalse(issubclass(CapReached, Exception))  # or the benchmark would try again

    def test_reservation_is_persisted_before_provider_dispatch(self) -> None:
        observed: list[list[dict[str, Any]]] = []

        def answer(_: Any) -> Any:
            observed.append([json.loads(line) for line in self.path.read_text().splitlines()])
            return stream(wire(events(message("ok"))))

        self.provider.answer = answer
        self.ask(self.client(cap=1000))
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0][0]["kind"], "reserve")
        self.assertEqual(observed[0][0]["request_bytes"], len(json.dumps(self.provider.seen[0][2]).encode()))

    def test_existing_owner_cannot_raise_the_cap_even_if_it_started_first(self) -> None:
        first = Ledger(self.path, 1, 1, 1e6, 1, model="m-1")
        second = Ledger(self.path, 2, 1, 1e6, 1, model="m-1")
        first.hold(0)
        with self.assertRaises((ValueError, CapReached)):
            second.hold(0)

    def test_an_amount_alone_cannot_settle_another_owners_hold(self) -> None:
        first = Ledger(self.path, 2, 1, 1e6, 1, model="m-1")
        second = Ledger(self.path, 2, 1, 1e6, 1, model="m-1")
        ticket = first.hold(0)
        with self.assertRaises(ValueError):
            second.settle(ticket, None)
        with self.assertRaises(ValueError):
            first.settle(float(ticket), None)
        first.settle(ticket, None)

    def test_invalid_budget_values_are_rejected(self) -> None:
        cases = (
            (0.0, 1.0, 1.0, 50),
            (-1.0, 1.0, 1.0, 50),
            (1.0, 0.0, 1.0, 50),
            (1.0, 1.0, 0.0, 50),
            (float("nan"), 1.0, 1.0, 50),
            (1.0, float("inf"), 1.0, 50),
            (1.0, 1.0, -1.0, 50),
            (1.0, 1.0, 1.0, 0),
        )
        for values in cases:
            with self.subTest(values), self.assertRaises(ValueError):
                Ledger(self.path, *values, model="m-1")

    def test_invalid_ledger_evidence_fails_closed(self) -> None:
        for evidence in ('{"usd": NaN}', "not json", '{"kind": "reserve", "usd": 1}'):
            with self.subTest(evidence):
                self.path.write_text(evidence + "\n")
                with self.assertRaises(ValueError):
                    Ledger(self.path, 10.0, 1.0, 1.0, 50, model="m-1")
                self.path.unlink()

    def test_existing_ledger_records_remain_readable(self) -> None:
        self.path.write_text('{"at": 0, "usd": 1.25, "known": true, "note": "old"}\n')
        old = Ledger(self.path, 10.0, 1.0, 1.0, 50, model="m-1")
        self.assertEqual(old.spent, 1.25)
        with self.assertRaises(CapReached):
            old.hold(1)

    def test_budget_identity_survives_restart_and_settlement(self) -> None:
        first = Ledger(self.path, 3, 10, 1e6, 1, model="m-1")
        ticket = first.hold(0)
        first.settle(ticket, None)
        for settings in ((4, 10, 1e6, 1, "m-1"), (3, 10, 1e6, 1, "m-2"), (3, 0, 1e6, 1, "m-1"), (3, 10, 1e6, 2, "m-1")):
            cap, price, output, limit, model = settings
            with self.subTest(settings=settings), self.assertRaises((CapReached, ValueError)):
                Ledger(self.path, cap, price, output, limit, model=model).hold(0)

    def test_wrong_requested_or_returned_model_is_not_a_result(self) -> None:
        client = self.client(cap=1000)
        with self.assertRaises(CapReached):
            client.create(model="another", messages=HI)
        self.assertEqual(self.provider.seen, [])
        self.provider.answers[:] = [stream(wire(events(message("ok"), model="another")))]
        with self.assertRaises(CapReached):
            self.ask(client)
        self.assertEqual(len(self.provider.seen), 1)
        self.assertFalse(json.loads(self.path.read_text().splitlines()[-1])["known"])

    def test_an_unknown_charge_cannot_release_an_unsettled_budget(self) -> None:
        ledger = Ledger(self.path, 2, 1, 1e6, 1, model="m-1")
        ledger.settle(ledger.hold(0), None)
        reserve, settle = map(json.loads, self.path.read_text().splitlines())
        for record in ({**settle, "usd": 0.0}, {**settle, "known": None}):
            self.path.write_text(json.dumps(reserve) + "\n" + json.dumps(record) + "\n")
            with self.assertRaises(ValueError):
                ledger.hold(0)
        self.path.write_text(json.dumps(reserve))
        with self.assertRaises(ValueError):
            ledger.hold(0)

    def test_measured_usage_releases_only_the_unused_part_of_the_hold(self) -> None:
        ledger = Ledger(self.path, 10, 1e6, 1e6, 5, model="m")
        held = ledger.hold(5)
        ledger.settle(held, SimpleNamespace(usage=SimpleNamespace(input_tokens=2, output_tokens=1)))
        self.assertEqual(ledger.spent, 3)
        records = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual((records[1]["input_tokens"], records[1]["output_tokens"]), (2, 1))
        self.assertEqual(records[0]["reservation"], records[1]["reservation"])
        for index in (0, 1):
            with self.subTest(index=index):
                bad = list(records)
                bad[index] = {**bad[index], "usd": 0}
                self.path.write_text("".join(json.dumps(row) + "\n" for row in bad))
                with self.assertRaises(ValueError):
                    ledger.hold(0)

    def test_two_process_owners_cannot_hold_the_same_budget(self) -> None:
        ready = self.path.with_name("ready")
        go = self.path.with_name("go")
        code = """
from pathlib import Path
import sys
import time
from measurements.responses_bridge import CapReached, Ledger

ledger = Ledger(Path(sys.argv[1]), 1.0, 1.0, 1e6, 1, model='m-1')
print("ready", flush=True)
while not Path(sys.argv[3]).exists():
    time.sleep(0.001)
try:
    ledger.hold(0)
    print("held", flush=True)
except CapReached:
    print("refused", flush=True)
"""
        processes = [
            subprocess.Popen(
                [sys.executable, "-c", code, str(self.path), str(ready), str(go)], stdout=subprocess.PIPE, text=True
            )
            for _ in range(2)
        ]
        try:
            for process in processes:
                self.assertEqual(process.stdout.readline().strip(), "ready")  # type: ignore[union-attr]
            go.touch()
            output = [process.communicate(timeout=30)[0].splitlines()[-1] for process in processes]
            for process in processes:
                process.stdout.close()  # type: ignore[union-attr]
        finally:
            go.touch()
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        self.assertEqual(sorted(output), ["held", "refused"])

    def test_a_crashed_owner_keeps_its_reservation_after_restart(self) -> None:
        code = (
            "from pathlib import Path; "
            "import os, sys; "
            "from measurements.responses_bridge import Ledger; "
            "Ledger(Path(sys.argv[1]), 1.0, 1.0, 1e5, 10, model='m-1').hold(0); "
            "os._exit(0)"
        )
        done = subprocess.run([sys.executable, "-c", code, str(self.path)], check=False, timeout=30)
        self.assertEqual(done.returncode, 0)
        restarted = Ledger(self.path, 1.0, 1.0, 1e5, 10, model="m-1")
        self.assertEqual(restarted.spent, 1.0)
        with self.assertRaises(CapReached):
            restarted.hold(0)

    def test_invalid_usage_is_charged_at_the_reserved_amount(self) -> None:
        ledger = Ledger(self.path, 100.0, 1e6, 1e6, 50, model="m-1")
        held = ledger.hold(0)
        ledger.settle(held, SimpleNamespace(usage=SimpleNamespace(input_tokens=-1, output_tokens=2)))
        self.assertEqual(ledger.spent, float(held))
        self.assertFalse(json.loads(self.path.read_text().splitlines()[-1])["known"])

    def test_runner_requires_a_run_directory(self) -> None:
        from measurements import responses_bridge

        with self.assertRaises(SystemExit) as raised:
            responses_bridge.main(
                [
                    "--model",
                    "gpt-6.3-astra",
                    "--ledger",
                    str(self.path),
                    "--cap-usd",
                    "10",
                    "--price-in",
                    "1",
                    "--price-out",
                    "1",
                    "--max-output",
                    "50",
                    str(self.path.parent / "benchmark.py"),
                ]
            )
        self.assertEqual(raised.exception.code, 2)

    def test_runner_binds_before_dispatch(self) -> None:
        import runpy
        import types

        run_dir = self.path.parent / "run"
        script = self.path.parent / "benchmark.py"
        script.write_text("pass", encoding="utf-8")
        fake_openai = types.ModuleType("openai")
        with (
            mock.patch.dict(sys.modules, {"openai": fake_openai}),
            mock.patch.object(runpy, "run_path") as dispatch,
        ):
            from measurements import responses_bridge

            responses_bridge.main(
                [
                    "--model",
                    "gpt-6.3-astra",
                    "--ledger",
                    str(self.path),
                    "--run",
                    str(run_dir),
                    "--cap-usd",
                    "10",
                    "--price-in",
                    "1",
                    "--price-out",
                    "1",
                    "--max-output",
                    "50",
                    str(script),
                ]
            )
        self.assertTrue((run_dir / ".plotarmor-budget.json").is_file())
        dispatch.assert_called_once_with(str(script), run_name="__main__")


if __name__ == "__main__":
    unittest.main()
