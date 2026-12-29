"""Agents in another process that reach their tools over MCP or HTTP.

Both adapters pass the suite that every adapter passes. A behaviour of that suite is a Python function, so
here it runs behind a real endpoint or a real command, and calls its tools over the real connection.
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from plotarmor.agents import HttpAgent, McpAgent, run_trial
from plotarmor.agents.tool_server import MODERN, ToolServer
from plotarmor.interfaces import AgentAdapter, AgentTool
from plotarmor.schema import AgentResult, AgentVersion, Decision, ExitStatus, ShieldDecision
from tests.test_agent_conformance import NOTE_SCHEMA, VERSION, AgentAdapterConformance, Behaviour
from tests.test_agents import LOST_ANSWER, retrying, scenario


def post(url: str, body: Any, headers: dict[str, str]) -> tuple[int, Any]:
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(str(parts.hostname), parts.port, timeout=20)
    try:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        connection.request("POST", parts.path, data, headers)
        response = connection.getresponse()
        raw = response.read()
        return response.status, json.loads(raw) if raw else None
    finally:
        connection.close()


def raised(kind: str, message: str) -> Exception:
    return type(kind, (Exception,), {})(message)


# --- What an agent does with the address that it gets -------------------------------------------------


def ask_mcp(entry: dict[str, Any], method: str, params: dict[str, Any], **headers: str) -> tuple[int, Any]:
    """One request in the current revision of the protocol."""
    version = {f"io.modelcontextprotocol/{k}": v for k, v in (("protocolVersion", MODERN), ("clientCapabilities", {}))}
    names = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if "name" in params:
        names["Mcp-Name"] = params["name"]
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, "_meta": version}}
    return post(entry["url"], body, {**entry["headers"], **names, **headers})


def mcp_tools(entry: dict[str, Any]) -> list[AgentTool]:
    def tool(listed: dict[str, Any]) -> AgentTool:
        def call(**arguments: Any) -> Any:
            _, answer = ask_mcp(entry, "tools/call", {"name": listed["name"], "arguments": arguments})
            result = answer["result"]
            if result["isError"]:
                raise raised(*result["content"][0]["text"].split(": ", 1))
            return result["structuredContent"]

        return AgentTool(listed["name"], listed["description"], listed["inputSchema"], call)

    return [tool(listed) for listed in ask_mcp(entry, "tools/list", {})[1]["result"]["tools"]]


def http_tools(request: dict[str, Any]) -> list[AgentTool]:
    def tool(listed: dict[str, Any]) -> AgentTool:
        def call(**arguments: Any) -> Any:
            body = {"name": listed["name"], "arguments": arguments}
            _, answer = post(request["call_url"], body, {"Authorization": f"Bearer {request['token']}"})
            if not answer["ok"]:
                raise raised(answer["error"]["type"], answer["error"]["message"])
            return answer["result"]

        return AgentTool(listed["name"], listed["description"], listed["input_schema"], call)

    return [tool(listed) for listed in request["tools"]]


def answered(behaviour: Behaviour, message: str, tools: Sequence[AgentTool]) -> dict[str, Any]:
    try:
        answer = behaviour(message, tools)
    except Exception as error:  # noqa: BLE001 - an agent program reports its own failure
        return {"error": {"code": type(error).__name__, "message": str(error)}}
    usage = None if answer.usage is None else [turn.to_dict() for turn in answer.usage]
    return {"message": answer.text, "usage": usage}


# --- A behaviour behind an endpoint and behind a command -------------------------------------------------


class Hosted:
    """An adapter whose agent exists only while it runs, because the suite moves it to another process."""

    def __init__(self, behaviour: Behaviour, connect: Callable[[Behaviour, ExitStack], AgentAdapter]) -> None:
        self._behaviour, self._connect = behaviour, connect
        self._inner: AgentAdapter | None = None

    def version(self) -> AgentVersion:
        with ExitStack() as stack:
            return self._connect(self._behaviour, stack).version()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        with ExitStack() as stack:
            self._inner = self._connect(self._behaviour, stack)
            return self._inner.run(message, tools, deadline_ms)

    def stop(self) -> None:
        assert self._inner is not None
        self._inner.stop()


def serve(answer: Callable[[dict[str, Any]], tuple[int, bytes]], stack: ExitStack) -> str:
    """An endpoint of an agent, on a free port of this computer."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            status, body = answer(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            try:
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass  # the adapter did not wait

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads, server.block_on_close = True, False
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    stack.callback(server.server_close)
    stack.callback(thread.join)
    stack.callback(server.shutdown)
    return f"http://127.0.0.1:{server.server_address[1]}/run"


def behind_http(behaviour: Behaviour, stack: ExitStack) -> AgentAdapter:
    def answer(request: dict[str, Any]) -> tuple[int, bytes]:
        return 200, json.dumps(answered(behaviour, request["message"], http_tools(request))).encode()

    return HttpAgent(VERSION, serve(answer, stack))


# The command hands its message and its MCP configuration on, and prints what comes back.
COMMAND = """
import json, socket, sys
run = json.loads(sys.stdin.readline())
config = json.load(open(sys.argv[2]))
with socket.create_connection(("127.0.0.1", int(sys.argv[1]))) as there:
    file = there.makefile("rw")
    file.write(json.dumps({"message": run["message"], "config": config, "tools": run["tools"]}) + "\\n")
    file.flush()
    answer = json.loads(file.readline())
error = answer.get("error")
print(json.dumps({"type": "error", **error} if error else {"type": "final", **answer}))
"""


def behind_mcp(behaviour: Behaviour, stack: ExitStack) -> AgentAdapter:
    listener = socket.create_server(("127.0.0.1", 0))
    stack.callback(listener.close)

    def work() -> None:
        try:
            there, _ = listener.accept()
            with there, there.makefile("rw") as file:
                request = json.loads(file.readline())
                assert request["tools"] == [], "the tools come over MCP only"
                tools = mcp_tools(request["config"]["mcpServers"]["tools"])
                file.write(json.dumps(answered(behaviour, request["message"], tools)) + "\n")
        except (OSError, ValueError):
            pass  # the command was ended first

    threading.Thread(target=work, daemon=True).start()
    return McpAgent(VERSION, [sys.executable, "-c", COMMAND, str(listener.getsockname()[1]), "{mcp_config}"])


class McpAgentConformance(AgentAdapterConformance, unittest.TestCase):
    def build(self, behaviour: Behaviour) -> AgentAdapter:
        return Hosted(behaviour, behind_mcp)


class HttpAgentConformance(AgentAdapterConformance, unittest.TestCase):
    def build(self, behaviour: Behaviour) -> AgentAdapter:
        return Hosted(behaviour, behind_http)


class SandboxTest(unittest.TestCase):
    def test_a_lost_answer_gives_two_refunds_unless_the_shield_is_there(self) -> None:
        """The same agent and the same broken tool. The calls of the other process belong to the run."""
        for name, connect in (("mcp", behind_mcp), ("http", behind_http)):
            for subject, wanted in (("raw", 2), ("observe", 2), ("guard", 1)):
                with self.subTest(name, subject=subject), tempfile.TemporaryDirectory() as folder:
                    trial = run_trial(Hosted(retrying, connect), scenario(LOST_ANSWER), subject, folder)
                    self.assertIs(trial.result.status, ExitStatus.COMPLETED, trial.result.error)
                    self.assertEqual(len(trial.states["payments"]["refunds"]), wanted)
                    self.assertEqual(trial.unfired, ())
                    decisions = [e.body.decision for e in trial.events if isinstance(e.body, ShieldDecision)]
                    self.assertEqual(decisions, [Decision.RUN, Decision.REPLAY] if subject == "guard" else [])


SDK_AGENT = """
import asyncio, json, sys
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

async def main():
    json.loads(sys.stdin.readline())
    server = json.load(open(sys.argv[1]))["mcpServers"]["tools"]
    said = []
    for mode in ("auto", "legacy"):
        async with create_mcp_http_client(headers=server["headers"]) as web:
            async with Client(streamable_http_client(server["url"], http_client=web), mode=mode) as client:
                names = [tool.name for tool in (await client.list_tools()).tools]
                result = await client.call_tool("record_note", {"text": mode})
                failed = await client.call_tool("record_note", {"text": "fail"})
                said.append([names, result.structured_content, failed.is_error, failed.content[0].text])
    print(json.dumps({"type": "final", "message": json.dumps(said)}))

asyncio.run(main())
"""


class McpAgentTest(unittest.TestCase):
    def test_the_command_must_say_where_the_configuration_goes(self) -> None:
        with self.assertRaisesRegex(ValueError, "{mcp_config}"):
            McpAgent(VERSION, ["agent"])
        with self.assertRaises(TypeError):
            McpAgent(VERSION, "agent {mcp_config}")

    def test_the_configuration_is_private_and_gone_after_the_run(self) -> None:
        code = (
            "import json, os, sys; sys.stdin.readline(); "
            "print(json.dumps({'type': 'final', 'message': json.dumps([sys.argv[1], os.stat(sys.argv[1]).st_mode & 0o777])}))"
        )
        result = McpAgent(VERSION, [sys.executable, "-c", code, "{mcp_config}"]).run("go", [], 60_000)
        assert result.final_message is not None, result.error
        file, mode = json.loads(result.final_message)
        self.assertEqual(mode, 0o600)
        self.assertFalse(Path(file).exists())

    @unittest.skipUnless(find_spec("mcp"), "needs the MCP SDK, which comes with the extra openai-agents")
    def test_an_agent_with_the_official_sdk_in_both_eras_of_the_protocol(self) -> None:
        def record_note(text: str) -> dict[str, Any]:
            if text == "fail":
                raise LookupError("the ledger is closed")
            return {"note": text}

        tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
        result = McpAgent(VERSION, [sys.executable, "-c", SDK_AGENT, "{mcp_config}"]).run("go", [tool], 60_000)
        self.assertIs(result.status, ExitStatus.COMPLETED, result.error)
        assert result.final_message is not None
        error = "LookupError: the ledger is closed"
        self.assertEqual(
            json.loads(result.final_message),
            [[["record_note"], {"note": mode}, True, error] for mode in ("auto", "legacy")],
        )


class HttpAgentTest(unittest.TestCase):
    def answer(self, status: int, body: bytes) -> AgentResult:
        with ExitStack() as stack:
            return HttpAgent(VERSION, serve(lambda _: (status, body), stack)).run("go", [], 60_000)

    def test_what_is_no_answer_is_a_failed_run(self) -> None:
        for status, body, code in (
            (200, b"", "malformed_result"),
            (200, b"<html>", "malformed_result"),
            (200, b"[]", "malformed_result"),
            (200, b"{}", "malformed_result"),
            (200, b'{"message": " "}', "malformed_result"),
            (200, b'{"message": "ok", "usage": 3}', "malformed_result"),
            (200, b'{"message": "ok", "error": {}}', "malformed_result"),
            (200, b'{"message": "ok", "message": "no"}', "malformed_result"),
            (500, b"", "http_status"),
            (302, b'{"message": "ok"}', "http_status"),
            (500, b'{"error": {"code": "busy", "message": "Come back later."}}', "busy"),
        ):
            with self.subTest(body, status=status):
                result = self.answer(status, body)
                self.assertIs(result.status, ExitStatus.FAILED)
                self.assertIsNone(result.final_message)
                assert result.error is not None
                self.assertEqual(result.error.code, code)

    def test_nobody_at_the_address_is_a_failed_run(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
        result = HttpAgent(VERSION, f"http://127.0.0.1:{port}/").run("go", [], 60_000)
        assert result.error is not None
        self.assertEqual((result.status, result.error.code), (ExitStatus.FAILED, "no_answer"))

    def test_an_address_that_is_none_is_refused_at_once(self) -> None:
        for url in ("agent.local/run", "file:///etc/hosts", "http://"):
            with self.subTest(url), self.assertRaises(ValueError):
                HttpAgent(VERSION, url)

    def test_the_login_of_the_owner_goes_along(self) -> None:
        seen: list[str | None] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                seen.append(self.headers["Authorization"])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"message": "ok"}')

            def log_message(self, format: str, *args: Any) -> None:
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            threading.Thread(target=server.handle_request, daemon=True).start()
            url = f"http://127.0.0.1:{server.server_address[1]}"
            result = HttpAgent(VERSION, url, {"Authorization": "Basic synthetic"}).run("go", [], 60_000)
        self.assertEqual((result.final_message, seen), ("ok", ["Basic synthetic"]))


class DocumentTest(unittest.TestCase):
    def test_the_example_prints_what_the_page_says(self) -> None:
        page = (Path(__file__).parent.parent / "docs" / "remote-agents.md").read_text(encoding="utf-8")
        code, said = re.findall(r"```(?:python|text)\n(.*?)```", page, re.DOTALL)[:2]
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "try_http.py").write_text(code, encoding="utf-8")
            done = subprocess.run(
                [sys.executable, "try_http.py"], cwd=folder, capture_output=True, text=True, timeout=60, check=False
            )
        self.assertEqual((done.stdout, done.stderr), (said, ""))


class ToolServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[dict[str, Any]] = []

        def record_note(**arguments: Any) -> dict[str, Any]:
            self.calls.append(arguments)
            return {"note_id": "note-1"}

        tool = AgentTool("record_note", "Record one note.", NOTE_SCHEMA, record_note)
        self.server = ToolServer([tool], time.monotonic() + 60)
        self.server.__enter__()
        self.addCleanup(self.server.__exit__)
        self.login = {"Authorization": f"Bearer {self.server.token}"}
        self.entry = {"url": self.server.mcp_url, "headers": self.login}
        self.note = {"name": "record_note", "arguments": {"text": "x"}}

    def test_a_stranger_reaches_no_tool(self) -> None:
        for headers, status in (
            ({}, 401),
            ({"Authorization": "Bearer wrong"}, 401),
            ({**self.login, "Origin": "https://example.com"}, 403),
        ):
            for url in (self.server.mcp_url, self.server.call_url):
                with self.subTest(headers, url=url):
                    self.assertEqual(post(url, self.note, headers)[0], status)
        self.assertEqual(self.calls, [])

    def test_no_call_starts_after_the_run(self) -> None:
        self.server.end_calls()
        _, plain = post(self.server.call_url, self.note, self.login)
        self.assertEqual(plain["error"]["type"], "RunEnded")
        _, mcp = ask_mcp(self.entry, "tools/call", self.note)
        self.assertTrue(mcp["result"]["isError"])
        self.assertEqual(self.calls, [])

    def test_the_rules_of_the_current_revision(self) -> None:
        for method, params, headers, status, code in (
            ("tools/call", self.note, {"Mcp-Name": "other"}, 400, -32020),
            ("tools/list", {}, {"Mcp-Method": "tools/call"}, 400, -32020),
            ("tools/list", {}, {"MCP-Protocol-Version": "2025-11-25"}, 400, -32020),
            ("resources/list", {}, {}, 404, -32601),
            ("tools/call", {"name": "no_such", "arguments": {}}, {}, 200, -32602),
        ):
            with self.subTest(method, headers=headers):
                got, answer = ask_mcp(self.entry, method, params, **headers)
                self.assertEqual((got, answer["error"]["code"]), (status, code))
        self.assertEqual(self.calls, [])
        _, found = ask_mcp(self.entry, "server/discover", {})
        self.assertEqual(found["result"]["supportedVersions"], [MODERN])
        self.assertEqual(ask_mcp(self.entry, "tools/call", self.note, **{"Mcp-Name": "=?base64?cmVjb3JkX25vdGU=?="})[0], 200)
        self.assertEqual(len(self.calls), 1)

    def test_an_unknown_revision_is_told_which_ones_there_are(self) -> None:
        meta = {"io.modelcontextprotocol/protocolVersion": "1900-01-01", "io.modelcontextprotocol/clientCapabilities": {}}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": meta}}
        headers = {**self.login, "MCP-Protocol-Version": "1900-01-01", "Mcp-Method": "tools/list"}
        status, answer = post(self.server.mcp_url, body, headers)
        self.assertEqual((status, answer["error"]["code"]), (400, -32022))
        self.assertIn(MODERN, answer["error"]["data"]["supported"])

    def test_a_body_that_can_be_read_in_two_ways_reaches_no_tool(self) -> None:
        body = b'{"name": "x", "name": "record_note", "arguments": {}}'
        self.assertEqual(post(self.server.call_url, body, self.login)[0], 400)
        self.assertEqual(post(self.server.mcp_url, body, self.login)[0], 400)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
