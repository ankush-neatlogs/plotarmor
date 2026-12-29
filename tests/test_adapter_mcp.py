"""PlotArmor between an MCP client and an MCP server: real processes, and a target system in a file."""

from __future__ import annotations

import json
import os
import queue
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from plotarmor.adapters.mcp import TASK_KEY, record_name, result_of, value_of
from plotarmor.interfaces import ToolError
from plotarmor.runtime import SqliteEventStore, read_run
from plotarmor.schema import Decision, ShieldDecision

SERVER = Path(__file__).parent / "mcp_refund_server.py"
SECONDS = 20.0
REFUND = {"order_id": "order-1", "amount": 50}
MODERN = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}
DECLARED: dict[str, Any] = {
    "create_refund": {
        "side_effect": "irreversible",
        "identity_fields": ["order_id"],
        "content_fields": ["amount"],
        "timeout_ms": 1000,
        "effect_id_field": "refund_id",
        "read_back": {"tool": "list_refunds", "items": "refunds"},
    },
    "list_refunds": {"side_effect": "read"},
}


class Client:
    """A scripted MCP client. It cannot tell whether it talks to the server or to the proxy."""

    def __init__(self, command: list[str], folder: Path) -> None:
        self._errors = (folder / "stderr.log").open("ab")
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._errors, cwd=folder
        )
        self._lines: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self._id = 0

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self._lines.put(line)
        self._lines.put(b"")

    def send(self, line: bytes) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(line)
        self.process.stdin.flush()

    def line(self, seconds: float = SECONDS) -> bytes:
        """The next line, or nothing if the other side has closed."""
        return self._lines.get(timeout=seconds)

    def start(self, method: str, params: dict[str, Any] | None = None) -> int:
        self._id += 1
        message = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        self.send(json.dumps(message).encode() + b"\n")
        return self._id

    def call(self, name: str, arguments: dict[str, Any], **params: Any) -> Any:
        """The message with the answer, or None if the connection ended first."""
        id = self.start("tools/call", {"name": name, "arguments": arguments, **params})
        line = self.line()
        if not line:
            return None
        message = json.loads(line)
        assert message["id"] == id, message
        return message

    def close(self) -> int:
        assert self.process.stdin is not None and self.process.stdout is not None
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            status = self.process.wait(SECONDS)
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            self.process.stdout.close()
            self._errors.close()
        return status


class ProxyCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def server(self, lose: str = "") -> list[str]:
        return [sys.executable, str(SERVER), str(self.folder), *([lose] if lose else [])]

    def direct(self, lose: str = "") -> Client:
        return self._client(self.server(lose))

    def armored(self, lose: str = "", task: str | None = "ticket-1", **settings: Any) -> Client:
        config = self.folder / "plotarmor-mcp.json"
        config.write_text(json.dumps({"tools": DECLARED, **settings}))
        command = [sys.executable, "-m", "plotarmor.adapters.mcp", "--config", str(config)]
        return self._client([*command, *(["--task-id", task] if task else []), "--", *self.server(lose)])

    def _client(self, command: list[str]) -> Client:
        client = Client(command, self.folder)
        self.addCleanup(client.close)
        return client

    def refunds(self) -> list[dict[str, Any]]:
        ledger = self.folder / "ledger.jsonl"
        return [json.loads(line) for line in ledger.read_text().splitlines()] if ledger.exists() else []

    def told(self) -> str:
        return (self.folder / "stderr.log").read_text()

    def decisions(self) -> list[Decision]:
        file = self.folder / ".plotarmor" / "events.db"
        with closing(sqlite3.connect(file)) as database:
            runs = database.execute("SELECT DISTINCT org_id, project_id, run_id FROM events").fetchall()
        with closing(SqliteEventStore(file)) as store:
            bodies = [event.body for run in runs for event in read_run(store, *run)]
        return [body.decision for body in bodies if isinstance(body, ShieldDecision)]


class LostAnswerTest(ProxyCase):
    """The failure that the proxy exists for: the refund is made, its answer gets lost, the client tries again."""

    def test_the_server_dies_after_the_refund(self) -> None:
        for name, connect, wanted in (("direct", self.direct, 2), ("armored", self.armored, 1)):
            with self.subTest(name):
                (self.folder / "ledger.jsonl").unlink(missing_ok=True)
                first = connect("exit")
                lost = first.call("create_refund", REFUND)
                self.assertEqual(first.close(), 3)
                again = connect("exit").call("create_refund", REFUND)  # a client starts the server anew
                self.assertEqual(again["result"]["structuredContent"]["amount"], 50)
                self.assertEqual(len(self.refunds()), wanted)
                if name == "armored":
                    self.assertTrue(lost["result"]["isError"])
                    self.assertIn("Call it again with the same values", lost["result"]["content"][0]["text"])
                    self.assertEqual(again["result"]["structuredContent"]["refund_id"], "re_1")

    def test_the_server_never_answers(self) -> None:
        client = self.direct("silent")
        client.start("tools/call", {"name": "create_refund", "arguments": REFUND})
        client.start("tools/call", {"name": "create_refund", "arguments": REFUND})
        client.line()  # only the second one is answered
        self.assertEqual(len(self.refunds()), 2)
        (self.folder / "ledger.jsonl").unlink()

        client = self.armored("silent")
        lost = client.call("create_refund", REFUND)
        self.assertIn("did not answer within 1000 ms", lost["result"]["content"][0]["text"])
        again = client.call("create_refund", {**REFUND, "note": "a second try"})
        self.assertEqual(again["result"]["structuredContent"]["refund_id"], "re_1")
        self.assertEqual(len(self.refunds()), 1)
        self.assertEqual(self.decisions(), [Decision.RUN, Decision.REPLAY])

    def test_the_client_cancels_and_tries_again(self) -> None:
        client = self.armored("slow")
        first = client.start("tools/call", {"name": "create_refund", "arguments": REFUND})
        while not self.refunds():
            threading.Event().wait(0.01)
        cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": first}}
        client.send(json.dumps(cancel).encode() + b"\n")
        again = client.call("create_refund", REFUND)  # the answer to the first one must not come
        self.assertEqual(again["result"]["structuredContent"]["refund_id"], "re_1")
        self.assertEqual(len(self.refunds()), 1)

    def test_without_a_read_back_nobody_can_tell_so_it_is_refused(self) -> None:
        tools = {"create_refund": {k: v for k, v in DECLARED["create_refund"].items() if k != "read_back"}}
        client = self.armored("silent", tools=tools)
        client.call("create_refund", REFUND)
        again = client.call("create_refund", REFUND)
        self.assertTrue(again["result"]["isError"])
        self.assertIn("Nobody knows yet whether create_refund", again["result"]["content"][0]["text"])
        self.assertEqual(len(self.refunds()), 1)

    def test_a_list_that_is_cut_off_is_no_proof_that_nothing_happened(self) -> None:
        (self.folder / "paged").touch()
        client = self.armored("silent")
        client.call("create_refund", REFUND)
        again = client.call("create_refund", REFUND)
        self.assertTrue(again["result"]["isError"])
        self.assertEqual(len(self.refunds()), 1)


class RepeatTest(ProxyCase):
    def test_a_repeat_gets_the_whole_first_answer_also_in_another_process(self) -> None:
        client = self.armored()
        first = client.call("create_refund", REFUND)
        self.assertEqual(client.call("create_refund", REFUND)["result"], first["result"])
        client.close()
        other = self.armored()
        self.assertEqual(other.call("create_refund", REFUND)["result"], first["result"])
        self.assertEqual(first["result"]["content"][0]["text"], "Refunded 50 for order-1.")
        self.assertEqual(len(self.refunds()), 1)

    def test_other_content_is_refused(self) -> None:
        client = self.armored()
        client.call("create_refund", REFUND)
        other = client.call("create_refund", {**REFUND, "amount": 60})
        self.assertTrue(other["result"]["isError"])
        self.assertIn("already done: re_1 with amount 50", other["result"]["content"][0]["text"])
        self.assertEqual(len(self.refunds()), 1)

    def test_another_task_order_or_project_is_other_work(self) -> None:
        client = self.armored(tools={"create_refund": {**DECLARED["create_refund"], "read_back": None}})
        client.call("create_refund", REFUND)
        client.call("create_refund", {**REFUND, "order_id": "order-2"})
        client.call("create_refund", REFUND, _meta={TASK_KEY: "ticket-2"})
        self.assertEqual(len(self.refunds()), 3)
        client.call("create_refund", REFUND, _meta={TASK_KEY: "ticket-2"})
        self.assertEqual(len(self.refunds()), 3)
        client.close()
        # The same claims file, but the claims of another project are never seen.
        self.armored(project="other").call("create_refund", REFUND)
        self.assertEqual(len(self.refunds()), 4)

    def test_an_error_of_the_server_counts_as_unknown_unless_the_owner_says_more(self) -> None:
        wrong = {**REFUND, "amount": -1}
        client = self.armored()
        self.assertEqual(client.call("create_refund", wrong), self.direct().call("create_refund", wrong))
        client.close()
        errors = {"create_refund": {**DECLARED["create_refund"], "read_back": None, "errors": {"tool_error": "no_effect"}}}
        client = self.armored(tools=errors, task="ticket-2")
        client.call("create_refund", wrong)
        client.call("create_refund", REFUND)  # nothing was written, so the corrected call goes through
        self.assertEqual(len(self.refunds()), 1)

    def test_a_server_that_asks_back_has_not_done_it(self) -> None:
        """Revision 2026-07-28: the client sends the same call again with what the server asked for."""
        how = {**DECLARED["create_refund"], "errors": {"input_required": "no_effect"}}
        client = self.armored(tools={"confirm_refund": how})
        asked = client.call("confirm_refund", REFUND)
        self.assertEqual(asked["result"]["resultType"], "input_required")
        done = client.call("confirm_refund", REFUND, inputResponses={}, requestState="opaque")
        self.assertEqual(done["result"]["structuredContent"]["refund_id"], "re_1")
        client.call("confirm_refund", REFUND, inputResponses={}, requestState="opaque")
        self.assertEqual(len(self.refunds()), 1)

    def test_calls_at_the_same_time_make_one_refund(self) -> None:
        client = self.armored()
        ids = {client.start("tools/call", {"name": "create_refund", "arguments": REFUND}) for _ in range(5)}
        answers = [json.loads(client.line()) for _ in ids]
        self.assertEqual({answer["id"] for answer in answers}, ids)
        self.assertEqual({answer["result"]["structuredContent"]["refund_id"] for answer in answers}, {"re_1"})
        self.assertEqual(len(self.refunds()), 1)


class UnprotectedTest(ProxyCase):
    def test_a_tool_that_nobody_declared_is_reported_before_and_during_the_call(self) -> None:
        client = self.armored()
        client.start("tools/list")
        listed = json.loads(client.line())
        self.assertIn("shop.pay is not declared, so it is NOT protected", self.told())
        self.assertIn("The server says readOnlyHint and idempotentHint, but that is a hint and no proof", self.told())
        self.assertEqual(len(listed["result"]["tools"]), 4)
        for _ in range(2):  # it goes through each time, and the record says so
            self.assertNotIn("isError", client.call("shop.pay", REFUND)["result"])
        self.assertEqual(len(self.refunds()), 2)
        self.assertEqual(self.decisions(), [Decision.UNPROTECTED, Decision.UNPROTECTED])

    def test_a_declaration_that_does_not_fit_the_server_is_reported(self) -> None:
        wrong = {**DECLARED["create_refund"], "identity_fields": ["orderId"], "read_back": None}
        client = self.armored(tools={"create_refund": wrong, "refnud": {"side_effect": "write"}})
        client.start("tools/list")
        client.line()
        self.assertIn("create_refund has no argument orderId", self.told())
        self.assertIn("refnud is declared, but the server has no such tool", self.told())

    def test_a_call_without_its_identity_is_reported(self) -> None:
        client = self.armored()
        client.call("create_refund", {"amount": 50, "order_id": None})
        self.assertIn("create_refund was called without order_id", self.told())
        self.assertEqual(self.decisions(), [Decision.UNPROTECTED])

    def test_without_a_task_it_says_how_far_the_protection_goes(self) -> None:
        client = self.armored(task=None)
        client.call("create_refund", REFUND)
        client.call("create_refund", REFUND)
        self.assertEqual(len(self.refunds()), 1)
        self.assertIn("There is no task id", self.told())

    def test_observe_mode_changes_nothing(self) -> None:
        client = self.armored(mode="observe")
        client.call("create_refund", REFUND)
        client.call("create_refund", REFUND)
        self.assertEqual(len(self.refunds()), 2)

    def test_a_message_that_can_be_read_in_two_ways_does_not_reach_the_server(self) -> None:
        client = self.armored()
        call = json.dumps({"name": "create_refund", "arguments": REFUND})
        for line, code in (
            (f'{{"jsonrpc":"2.0","id":1,"method":"ping","method":"tools/call","params":{call}}}', -32700),
            (f'{{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{call}', -32700),
            ('{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"create_refund","arguments":[]}}', -32602),
        ):
            with self.subTest(line):
                client.send(line.encode() + b"\n")
                self.assertEqual(json.loads(client.line())["error"]["code"], code)
        client.send(f'[{{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{call}}}]\n'.encode())
        self.assertEqual([item["id"] for item in json.loads(client.line())], [7])
        client.send(f'{{"jsonrpc":"2.0","method":"tools/call","params":{call}}}\n'.encode())  # it has no id
        client.start("ping")
        client.line()
        self.assertEqual(self.refunds(), [])
        self.assertEqual((self.folder / "received.log").read_bytes().count(b"\n"), 1)


class PassThroughTest(ProxyCase):
    LINES = (
        b'{"id":1, "jsonrpc":"2.0","method":"initialize","params":{"protocolVersion":"2025-11-25","x":"\\u00e9"}}\n',
        b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n',
        b'{"jsonrpc": "2.0" , "id":"a", "method":"tools/list"}\n',
        '{"jsonrpc":"2.0","id":3,"method":"server/discover","params":{"_meta":{"é":1.0}}}\n'.encode(),
        b'{"jsonrpc":"2.0","id":"server-1","result":{"roots":[]}}\n',
        b'{"jsonrpc":"2.0","id":4,"params":{"arguments":{"order_id":"o-9"},"name":"list_refunds"},"method":"tools/call"}\n',
        b'{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"no_such_tool"}}\n',
        b'{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"create_refund","arguments":{"order_id":"o","amount":5.0}}}\n',
    )

    def test_every_byte_arrives_on_both_sides(self) -> None:
        seen = []
        for connect in (self.direct, self.armored):
            (self.folder / "ledger.jsonl").unlink(missing_ok=True)
            client = connect()
            answers = []
            for line in self.LINES:
                client.send(line)
                if b'"id"' in line and b'"method"' in line:
                    answers.append(client.line())
            self.assertEqual(client.close(), 0)
            received = self.folder / "received.log"
            seen.append((answers, received.read_bytes()))
            received.unlink()
        self.assertEqual(len(seen[0][0]), 6)
        self.assertEqual(seen[0], (seen[0][0], b"".join(self.LINES)))
        # The proxy looks for older refunds before it claims a new one. That question is its own.
        answers, received_by_server = seen[1]
        self.assertEqual(answers, seen[0][0])
        own = [line for line in received_by_server.splitlines(True) if b'"id":"plotarmor-' in line]
        self.assertEqual(len(own), 1)
        self.assertEqual(received_by_server.replace(own[0], b""), seen[0][1])

    def test_its_own_question_speaks_the_protocol_of_the_client(self) -> None:
        client = self.armored()
        client.call("create_refund", REFUND, _meta={**MODERN, "progressToken": 1})
        lines = [json.loads(line) for line in (self.folder / "received.log").read_bytes().splitlines()]
        self.assertEqual([line["params"]["name"] for line in lines], ["list_refunds", "create_refund"])
        self.assertEqual(lines[0]["params"]["_meta"], MODERN)

    @unittest.skipUnless(os.name == "posix", "signals")
    def test_a_terminated_proxy_leaves_no_server(self) -> None:
        client = self.armored()
        client.start("ping")
        client.line()
        children = subprocess.run(
            ["pgrep", "-P", str(client.process.pid)], capture_output=True, text=True, check=False
        ).stdout.split()
        self.assertEqual(len(children), 1)
        client.process.send_signal(signal.SIGTERM)
        self.assertEqual(client.process.wait(SECONDS), 128 + signal.SIGTERM)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(children[0]), 0)


SDK_SERVER = """
import json, sys
from pathlib import Path
from mcp.server.mcpserver import MCPServer

ledger = Path(sys.argv[1]) / "ledger.jsonl"
server = MCPServer("refunds")

def refunds():
    return [json.loads(line) for line in ledger.read_text().splitlines()] if ledger.exists() else []

@server.tool()
def create_refund(order_id: str, amount: int) -> dict:
    made = {"refund_id": f"re_{len(refunds()) + 1}", "order_id": order_id, "amount": amount}
    lost = not refunds()
    with ledger.open("a") as file:
        file.write(json.dumps(made) + "\\n")
    if lost:
        import os
        os._exit(3)
    return made

@server.tool()
def list_refunds(order_id: str) -> list[dict]:
    return [made for made in refunds() if made["order_id"] == order_id]

server.run()
"""


@unittest.skipUnless(find_spec("mcp"), "needs the MCP SDK, which comes with the extra openai-agents")
class OfficialSdkTest(ProxyCase):
    """The client and the server of the official Python SDK, in both eras of the protocol."""

    def test_one_refund_with_a_real_client_and_a_real_server(self) -> None:
        import asyncio

        from mcp import Client as SdkClient
        from mcp import StdioServerParameters

        server = self.folder / "sdk_server.py"
        server.write_text(SDK_SERVER)
        read_back = {"tool": "list_refunds", "items": "result"}
        tools = {**DECLARED, "create_refund": {**DECLARED["create_refund"], "read_back": read_back}}

        async def refund(mode: str, command: list[str]) -> Any:
            parameters = StdioServerParameters(command=command[0], args=command[1:], cwd=str(self.folder))
            async with SdkClient(parameters, mode=mode) as client:
                self.assertEqual(len((await client.list_tools()).tools), 2)
                return await client.call_tool("create_refund", REFUND)

        async def both(mode: str, command: list[str]) -> Any:
            try:
                await refund(mode, command)
            except Exception:  # noqa: BLE001 - without PlotArmor the client only sees that the server is gone
                pass
            return await refund(mode, command)  # like a client that starts the server again

        direct = [sys.executable, str(server), str(self.folder)]
        for mode in ("legacy", "auto"):
            config = self.folder / f"{mode}.json"  # each ledger starts its ids again, so each needs its own claims
            config.write_text(json.dumps({"tools": tools, "folder": mode}))
            proxy = [sys.executable, "-m", "plotarmor.adapters.mcp", "--config", str(config), "--task-id", mode, "--"]
            for name, command, wanted in (("direct", direct, 2), ("armored", [*proxy, *direct], 1)):
                with self.subTest(mode, way=name):
                    (self.folder / "ledger.jsonl").unlink(missing_ok=True)
                    answer = asyncio.run(asyncio.wait_for(both(mode, command), 60))
                    self.assertFalse(answer.is_error)
                    # A tool that returns a plain dict has it as text only.
                    self.assertEqual(json.loads(answer.content[0].text)["refund_id"], f"re_{wanted}")
                    self.assertEqual(len(self.refunds()), wanted)


class DocumentTest(unittest.TestCase):
    def test_the_example_prints_what_the_page_says(self) -> None:
        root = Path(__file__).parent.parent
        page = (root / "docs" / "mcp.md").read_text(encoding="utf-8")
        done = subprocess.run(
            [sys.executable, "examples/mcp/example.py"], cwd=root, capture_output=True, text=True, timeout=60, check=False
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn(f"```text\n{done.stdout}```", page)
        self.assertIn((root / "examples" / "mcp" / "plotarmor-mcp.json").read_text(encoding="utf-8"), page)


class ConfigurationTest(ProxyCase):
    def test_a_mistake_is_told_and_no_server_starts(self) -> None:
        refund = DECLARED["create_refund"]
        for settings, message in (
            ({"tools": []}, 'needs "tools"'),
            ({"tols": {}}, "no setting tols"),
            ({"tools": {"create_refund": {}}}, "needs side_effect"),
            ({"tools": {"create_refund": {**refund, "identity": 1}}}, "no setting identity"),
            ({"tools": {"create_refund": {**refund, "timeout_ms": None}}}, "needs timeout_ms"),
            ({"tools": {"create_refund": {**refund, "read_back": {"name": "x"}}}}, "read_back needs the name of a tool"),
            ({"tools": {"create_refund": {**refund, "effect_id_field": None}}}, "read_back needs effect_id_field"),
            ({"mode": "gaurd"}, "gaurd"),
        ):
            with self.subTest(message):
                client = self.armored(**settings)
                self.assertEqual(client.line(), b"")
                self.assertEqual(client.close(), 2)
                self.assertIn(message, self.told())
                self.assertNotIn("Traceback", self.told())
        self.assertFalse((self.folder / "received.log").exists())

    def test_names_with_other_characters_stay_apart(self) -> None:
        self.assertEqual(record_name("create_refund"), "create_refund")
        self.assertNotEqual(record_name("a.b"), record_name("a_b"))
        self.assertNotEqual(record_name("a.b"), record_name("a/b"))


class ResultTest(unittest.TestCase):
    def test_a_result_comes_back_as_it_was(self) -> None:
        for result in (
            {"content": [{"type": "text", "text": '{"a": 1}'}], "structuredContent": {"a": 1}},
            {"content": [{"type": "text", "text": "Done."}], "structuredContent": {"a": 1}},
            {"content": [{"type": "text", "text": "Done."}]},
            {"content": [{"type": "image", "data": "", "mimeType": "image/png"}, {"type": "text", "text": "x"}]},
            {"content": [{"type": "text", "text": "two"}], "structuredContent": [1, 2]},
        ):
            with self.subTest(result):
                self.assertEqual(result_of(value_of(result)), {"resultType": "complete", **result})

    def test_what_is_no_answer_of_the_tool_is_never_taken_for_one(self) -> None:
        for result, code in (
            (None, "no_result"),
            ({}, "no_result"),
            ({"task": {"taskId": "1"}}, "no_result"),
            ({"resultType": "input_required", "requestState": "x"}, "input_required"),
            ({"resultType": "task", "content": []}, "task"),
            ({"content": [], "isError": True}, "tool_error"),
            ({"content": [], "structuredContent": {"code": "closed"}, "isError": True}, "closed"),
        ):
            with self.subTest(code, result=result), self.assertRaises(ToolError) as caught:
                value_of(result)
            self.assertEqual(caught.exception.code, code)


if __name__ == "__main__":
    unittest.main()
