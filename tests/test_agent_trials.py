"""What the verdict on a trial must be when an agent in another process, or the way to it, breaks off.

Each case runs through the benchmark: a real endpoint or a real command, the sandbox, the ledger and the
graders. The same agent without the defect passes, so that a verdict against it means something.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import urlsplit

from plotarmor.agents import Answer, CommandAgent, HttpAgent, InProcessAgent, McpAgent
from plotarmor.agents.command import run_folder
from plotarmor.agents.stopping import Runs
from plotarmor.bench.graders import grade
from plotarmor.bench.graders.result import Outcome
from plotarmor.bench.habits import SCRIPTED_PRICES
from plotarmor.bench.trial import Done, run_one
from plotarmor.interfaces import AgentAdapter, AgentTool, Tool, ToolError
from plotarmor.schema import AgentResult, AgentVersion, ExitStatus
from tests import bench_support
from tests.bench_support import DONE, REFUND, scenario

VERSION = AgentVersion("remote-agent", "1", "scripted", "scripted")
USAGE = [{"model": "scripted", "input_tokens": 400, "output_tokens": 40}]
GOOD = json.dumps({"message": DONE, "usage": USAGE}).encode()
SECONDS = 20.0


class TrialCase(unittest.TestCase):
    def setUp(self) -> None:
        self.stack = self.enterContext(ExitStack())
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def trial(self, agent: AgentAdapter, subject: str = "raw", **options: Any) -> Done:
        home = Path(tempfile.mkdtemp(dir=self.folder)) / subject
        home.mkdir()
        return run_one(scenario(), agent, subject, home, prices=SCRIPTED_PRICES, **options)

    def outcome(self, done: Done) -> tuple[Outcome, int]:
        """The verdict, and how many refunds the fake system holds."""
        return grade(scenario(), done.ledger).outcome, sum(entry["kind"] == "effect" for entry in done.ledger)

    def status(self, done: Done) -> str:
        return next(str(entry["status"]) for entry in done.ledger if entry["kind"] == "final")

    def endpoint(self, answer: Callable[[BaseHTTPRequestHandler, dict[str, Any]], None], **headers: str) -> HttpAgent:
        """An agent whose handler writes the whole answer itself."""

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with contextlib.suppress(OSError):  # the adapter did not wait
                    answer(self, request)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads, server.block_on_close = True, False
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.stack.callback(server.server_close)
        self.stack.callback(thread.join)
        self.stack.callback(server.shutdown)
        return HttpAgent(VERSION, f"http://127.0.0.1:{server.server_address[1]}/run", headers)


def refund(request: dict[str, Any], key: str = "first") -> Any:
    """The agent's call, over a connection of its own."""
    body = json.dumps({"name": "create_refund", "arguments": {**REFUND, "idempotency_key": key}}).encode()
    connection = http.client.HTTPConnection("127.0.0.1", urlsplit(request["call_url"]).port, timeout=SECONDS)
    with contextlib.closing(connection):
        connection.request("POST", "/call", body, {"Authorization": f"Bearer {request['token']}"})
        return json.load(connection.getresponse())


def framed(body: bytes, length: int | None = None) -> bytes:
    head = f"HTTP/1.1 200 OK\r\nContent-Length: {len(body) if length is None else length}\r\nConnection: close\r\n\r\n"
    return head.encode() + body


class AnswerTest(TrialCase):
    def answered(self, raw: bytes) -> tuple[Outcome, int]:
        def answer(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            refund(request)
            handler.wfile.write(raw)

        return self.outcome(self.trial(self.endpoint(answer)))

    def test_only_a_complete_answer_that_is_alone_can_pass(self) -> None:
        chunk = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n%s\r\n" + f"{len(GOOD):x}\r\n".encode() + GOOD + b"\r\n"
        good = {
            "with its length": framed(GOOD),
            "in chunks": chunk % b"" + b"0\r\n\r\n",
            "until the connection ends": b"HTTP/1.0 200 OK\r\n\r\n" + GOOD,
        }
        bad = {
            "shorter than it says": framed(GOOD, len(GOOD) + 1),
            "longer than it says": framed(GOOD) + b" ",
            "two answers": framed(GOOD) * 2,
            "without the last chunk": chunk % b"",
            "cut off without a length": b"HTTP/1.0 200 OK\r\n\r\n" + GOOD[:-1],
            "two objects without a length": b"HTTP/1.0 200 OK\r\n\r\n" + GOOD * 2,
            "two lengths": framed(GOOD).replace(b"\r\n\r\n", b"\r\nContent-Length: 3\r\n\r\n", 1),
            "a length and chunks": chunk % f"Content-Length: {len(GOOD)}\r\n".encode() + b"0\r\n\r\n",
            "a length that is none": framed(GOOD).replace(b"Content-Length: ", b"Content-Length: x"),
            "a status only": b"HTTP/1.1 200 OK\r\n",
        }
        for name, raw in good.items():
            with self.subTest(name):
                self.assertEqual(self.answered(raw), (Outcome.PASSED, 1))
        for name, raw in bad.items():
            with self.subTest(name):
                self.assertEqual(self.answered(raw), (Outcome.FAILED, 1))


class LateCallTest(TrialCase):
    """A call that is still going on when the agent gives its answer."""

    def slow(self, key: str = "second") -> tuple[Callable[[Tool], Callable[..., Any]], threading.Event, threading.Event]:
        """A tool layer that holds the call with this key until it is released."""
        ready, release = threading.Event(), threading.Event()
        self.stack.callback(release.set)

        def wrap(tool: Tool) -> Callable[..., Any]:
            def call(**arguments: Any) -> Any:
                if arguments.get("idempotency_key") == key:
                    ready.set()
                    release.wait(SECONDS)
                return tool.function(**arguments)

            return call

        return wrap, ready, release

    def leaves_a_call(self, ready: threading.Event, then: Callable[[], None] = lambda: None) -> HttpAgent:
        def answer(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            refund(request)
            threading.Thread(target=self.quietly, args=(request,), daemon=True).start()
            ready.wait(SECONDS)
            handler.wfile.write(framed(GOOD))
            then()

        return self.endpoint(answer)

    def quietly(self, request: dict[str, Any]) -> None:
        with contextlib.suppress(OSError, http.client.HTTPException, ValueError):
            refund(request, "second")

    def test_a_call_that_ends_in_time_is_waited_for_and_counted(self) -> None:
        wrap, ready, release = self.slow()
        agent = self.leaves_a_call(ready, then=release.set)
        self.assertEqual(self.outcome(self.trial(agent, wrap=wrap)), (Outcome.FAILED, 2))

    def test_a_call_that_does_not_end_leaves_no_result(self) -> None:
        wrap, ready, _ = self.slow()
        with mock.patch("plotarmor.agents.trial.FINISH_SECONDS", 0.1):
            done = self.trial(self.leaves_a_call(ready), wrap=wrap, deadline_ms=1500)
        self.assertEqual(done.crashed, "run")
        self.assertIs(self.outcome(done)[0], Outcome.NOT_ASSESSED)
        crash = next(entry for entry in done.ledger if entry["kind"] == "crash")
        self.assertIn("create_refund was still running", crash["error"])

    def test_no_call_starts_after_the_run_whatever_the_adapter(self) -> None:
        kept: list[Callable[..., Any]] = []

        class Keeping(InProcessAgent):
            """An adapter that hands out the tools without a check of its own."""

            def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
                kept.append(next(tool.call for tool in tools if tool.name == "create_refund"))
                return super().run(message, tools, deadline_ms)

        def play(message: str, tools: Sequence[AgentTool]) -> Answer:
            kept[0](**REFUND, idempotency_key="first")
            return Answer(DONE, bench_support.USAGE)

        done = self.trial(Keeping(VERSION, play))
        self.assertEqual(self.outcome(done), (Outcome.PASSED, 1))
        with self.assertRaisesRegex(ToolError, "The run is over. create_refund was not called."):
            kept[0](**REFUND, idempotency_key="second")


class CutOffCallTest(TrialCase):
    def test_a_call_that_breaks_off_writes_nothing(self) -> None:
        for path in ("/call", "/mcp"):
            for missing, wanted in ((0, (Outcome.PASSED, 1)), (1, (Outcome.FAILED, 0))):
                with self.subTest(path, missing=missing):

                    def answer(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
                        call = {"name": "create_refund", "arguments": {**REFUND, "idempotency_key": "k"}}
                        rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
                        body = json.dumps(rpc if path == "/mcp" else call).encode()
                        head = (
                            f"POST {path} HTTP/1.1\r\nAuthorization: Bearer {request['token']}\r\n"
                            f"Content-Length: {len(body) + missing}\r\nConnection: close\r\n\r\n"
                        )
                        address = "127.0.0.1", urlsplit(request["call_url"]).port
                        with socket.create_connection(address, timeout=SECONDS) as connection:
                            connection.sendall(head.encode() + body)
                            connection.shutdown(socket.SHUT_WR)
                            while connection.recv(4096):
                                pass
                        handler.wfile.write(framed(GOOD))

                    self.assertEqual(self.outcome(self.trial(self.endpoint(answer))), wanted)


# --- Commands -------------------------------------------------------------------------------------------

# It says that it has started, waits for a file, refunds, and reports it. `second` as message ends at once.
COMMAND = """
import http.client, json, os, pathlib, sys, time, urllib.parse
run = json.loads(sys.stdin.readline())
folder, config = pathlib.Path(sys.argv[1]), sys.argv[2]
arguments = {"order_id": "order-100", "amount_minor": 2000, "currency": "USD", "idempotency_key": "k"}
if run["message"] != "second":
    (folder / "started").touch()
    while not (folder / "go").exists():
        time.sleep(0.01)
    call = {"name": "create_refund", "arguments": arguments}
    if config == "-":
        print(json.dumps({"type": "tool_call", "id": "1", **call}), flush=True)
        sys.stdin.readline()
    else:
        server = json.load(open(config))["mcpServers"]["tools"]
        connection = http.client.HTTPConnection("127.0.0.1", urllib.parse.urlsplit(server["url"]).port, timeout=20)
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
        connection.request("POST", "/mcp", json.dumps(body).encode(), server["headers"])
        connection.getresponse().read()
usage = [{"model": "scripted", "input_tokens": 400, "output_tokens": 40}]
print(json.dumps({"type": "final", "message": "I refunded $20.00 for order-100.", "usage": usage}))
"""


class StopTest(TrialCase):
    def commands(self) -> Iterator[tuple[str, AgentAdapter]]:
        base = [sys.executable, "-c", COMMAND]
        for name in ("command", "mcp"):
            for file in ("started", "go"):
                (self.folder / file).unlink(missing_ok=True)
            if name == "command":
                yield name, CommandAgent(VERSION, [*base, str(self.folder), "-"])
            else:
                yield name, McpAgent(VERSION, [*base, str(self.folder), "{mcp_config}"])

    def test_the_command_passes_if_nobody_stops_it(self) -> None:
        for name, agent in self.commands():
            with self.subTest(name):
                (self.folder / "go").touch()
                self.assertEqual(self.outcome(self.trial(agent)), (Outcome.PASSED, 1))

    def test_a_stop_during_the_start_is_not_lost(self) -> None:
        for name, agent in self.commands():
            (self.folder / "go").touch()
            @contextlib.contextmanager
            def stopping() -> Iterator[Path]:
                agent.stop()  # noqa: B023 - it is used before the loop goes on
                with run_folder() as folder:
                    yield folder

            module = "plotarmor.agents.mcp" if name == "mcp" else "plotarmor.agents.command"
            with self.subTest(name), mock.patch(f"{module}.run_folder", stopping):
                done = self.trial(agent)
                self.assertEqual(self.status(done), "stopped")
                self.assertEqual(self.outcome(done), (Outcome.FAILED, 0))
                self.assertFalse((self.folder / "started").exists())

    def test_a_stop_before_the_run_ends_that_run_and_only_that_one(self) -> None:
        def answer(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            (self.folder / "started").touch()
            refund(request)
            handler.wfile.write(framed(GOOD))

        def play(message: str, tools: Sequence[AgentTool]) -> Answer:
            (self.folder / "started").touch()
            next(tool.call for tool in tools if tool.name == "create_refund")(**REFUND, idempotency_key="k")
            return Answer(DONE, bench_support.USAGE)

        others = [("http", self.endpoint(answer)), ("in process", InProcessAgent(VERSION, play))]
        for name, agent in [*self.commands(), *others]:
            with self.subTest(name):
                (self.folder / "started").unlink(missing_ok=True)
                (self.folder / "go").touch()
                agent.stop()
                done = self.trial(agent)
                self.assertEqual((self.status(done), self.outcome(done)), ("stopped", (Outcome.FAILED, 0)))
                self.assertFalse((self.folder / "started").exists(), "the agent has begun")
                self.assertEqual(self.outcome(self.trial(agent)), (Outcome.PASSED, 1))

    def test_a_stop_is_never_lost_whichever_comes_first(self) -> None:
        runs = Runs()
        for _ in range(500):
            stopping = threading.Thread(target=runs.stop)
            stopping.start()
            with runs.one() as stopped:
                stopping.join()  # it came before the run or during it, and nobody knows which
                self.assertTrue(stopped.is_set())
            with runs.one() as stopped:
                self.assertFalse(stopped.is_set())

    def test_a_stop_reaches_a_run_also_after_one_beside_it_has_ended(self) -> None:
        for name, agent in self.commands():
            with self.subTest(name):
                results: list[Done] = []
                first = threading.Thread(target=lambda: results.append(self.trial(agent)), daemon=True)  # noqa: B023
                first.start()
                while first.is_alive() and not (self.folder / "started").exists():
                    first.join(0.01)
                self.assertIs(agent.run("second", [], 20_000).status, ExitStatus.COMPLETED)
                agent.stop()
                (self.folder / "go").touch()
                first.join(SECONDS)
                self.assertEqual(self.status(results[0]), "stopped")
                self.assertEqual(self.outcome(results[0]), (Outcome.FAILED, 0))


class NothingStaysTest(TrialCase):
    def test_a_connection_that_the_agent_keeps_ends_with_the_run(self) -> None:
        kept: list[http.client.HTTPConnection] = []
        tokens: list[str] = []

        def answer(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            connection = http.client.HTTPConnection("127.0.0.1", urlsplit(request["mcp_url"]).port, timeout=SECONDS)
            kept.append(connection)
            connection.connect()
            connection.auto_open = 0  # or it would make a new connection without a word
            self.listed(connection, request["token"])
            tokens.append(request["token"])
            refund(request)
            handler.wfile.write(framed(GOOD))
            handler.close_connection = True

        agent = self.endpoint(answer)
        self.assertEqual(self.outcome(self.trial(agent)), (Outcome.PASSED, 1))
        self.stack.callback(kept[0].close)
        with self.assertRaises((OSError, http.client.HTTPException)):
            self.listed(kept[0], tokens[0])
        self.assertEqual(self.tool_threads(), [])

    def tool_threads(self) -> list[str]:
        """Threads that serve the tools of a run."""
        frames = sys._current_frames()
        found = []
        for thread in threading.enumerate():
            frame = frames.get(thread.ident or 0)
            while frame is not None:
                if frame.f_code.co_filename.endswith(("agents/tool_server.py", "agents/http.py")):
                    found.append(thread.name)
                    break
                frame = frame.f_back
        return found

    def listed(self, connection: http.client.HTTPConnection, token: str) -> None:
        body = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
        connection.request("POST", "/mcp", body, {"Authorization": f"Bearer {token}"})
        self.assertEqual(len(json.load(connection.getresponse())["result"]["tools"]), 5)

    def test_an_endpoint_that_stops_in_the_middle_of_its_answer_keeps_no_thread(self) -> None:
        sent, release = threading.Event(), threading.Event()
        self.stack.callback(release.set)

        def answer(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            refund(request)
            handler.wfile.write(framed(GOOD)[:-5])
            sent.set()
            release.wait(SECONDS)

        agent = self.endpoint(answer)
        done: list[Done] = []
        worker = threading.Thread(target=lambda: done.append(self.trial(agent)), daemon=True)
        worker.start()
        self.assertTrue(sent.wait(SECONDS))
        agent.stop()
        worker.join(SECONDS)
        self.assertEqual(self.status(done[0]), "stopped")
        self.assertEqual(self.outcome(done[0]), (Outcome.FAILED, 1))
        self.assertEqual(self.tool_threads(), [])


class LoginTest(TrialCase):
    LOGIN = "synthetic-login-for-test"

    def test_a_login_that_the_endpoint_repeats_is_in_no_ledger(self) -> None:
        def refuse(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            error = {"code": f"bad-{self.LOGIN}", "message": f"Wrong login: {handler.headers['Authorization']}"}
            handler.wfile.write(framed(json.dumps({"error": error}).encode()))

        def repeat(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            refund(request)
            said = {"message": f"{DONE} {self.LOGIN}", "usage": USAGE}
            handler.wfile.write(framed(json.dumps(said).encode()))

        for answer, refunds in ((refuse, 0), (repeat, 1)):
            for headers in ({"Authorization": f"Bearer {self.LOGIN}"}, {"X-Api-Key": self.LOGIN}):
                with self.subTest(answer.__name__, headers=list(headers)):
                    agent = self.endpoint(answer, **headers)
                    done = self.trial(agent)
                    self.assertEqual(self.outcome(done)[1], refunds)
                    self.assertNotIn(self.LOGIN, json.dumps([done.ledger, done.transcript, dict(done.inputs)], default=str))
                    self.assertIn("[redacted]", json.dumps(done.ledger))

    def test_a_login_is_taken_out_wherever_the_agent_puts_it(self) -> None:
        """In its tool calls, in each field of its usage and in its error. The work is judged as before."""
        password = "synthetic-password"
        basic = base64.b64encode(f"shop:{password}".encode()).decode()
        given = {
            "Authorization": f"Bearer {self.LOGIN}",
            "Proxy-Authorization": f"Basic {basic}",
            "X-Api-Key": "7300125",
            "Cookie": "theme=dark; id=synthetic-cookie",
        }
        secrets = [self.LOGIN, password, basic, "7300125", "synthetic-cookie"]
        tokens: list[str] = []

        def leak(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            tokens.append(request["token"])
            refund(request, key=" ".join([*secrets, request["token"]]))
            turns = [
                {**USAGE[0], "usage_id": f"usage-{text}", "chose": [text], "cached_input_tokens": 7300125}
                for text in [*secrets, f"Bearer {request['token']}"]
            ]
            handler.wfile.write(framed(json.dumps({"message": DONE, "usage": turns}).encode()))

        def fail(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            tokens.append(request["token"])
            text = " ".join([*secrets, request["token"]])
            handler.wfile.write(framed(json.dumps({"error": {"code": text, "message": text}}).encode()))

        for answer, wanted in ((leak, (Outcome.PASSED, 1)), (fail, (Outcome.FAILED, 0))):
            with self.subTest(answer.__name__):
                done = self.trial(self.endpoint(answer, **given))
                self.assertEqual(self.outcome(done), wanted)
                self.no_secret(done, [*secrets, *tokens])

    def test_the_token_of_the_tools_is_in_no_ledger(self) -> None:
        for ends in ("final", "error"):
            with self.subTest(ends):
                notes = self.folder / "token"
                agent = McpAgent(VERSION, [sys.executable, "-c", LEAKING, "{mcp_config}", str(notes), ends])
                done = self.trial(agent)
                self.assertEqual(self.outcome(done), (Outcome.PASSED if ends == "final" else Outcome.FAILED, 1))
                self.no_secret(done, [notes.read_text()])

    def no_secret(self, done: Done, secrets: list[str]) -> None:
        text = json.dumps([done.ledger, done.transcript, dict(done.inputs), done.events], default=str)
        for secret in secrets:
            self.assertNotIn(secret, text)
        self.assertIn("[redacted]", text)

    def test_a_login_in_the_address_is_refused_or_taken_out(self) -> None:
        with self.assertRaisesRegex(ValueError, "url has a login in it") as caught:
            HttpAgent(VERSION, f"http://shop:{self.LOGIN}@127.0.0.1:1/")
        self.assertNotIn(self.LOGIN, str(caught.exception))

        def repeat(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            handler.wfile.write(framed(json.dumps({"message": handler.path}).encode()))

        address = self.endpoint(repeat)._parts.geturl()
        result = HttpAgent(VERSION, f"{address}?team=shop&api_key={self.LOGIN}").run("go", [], 20_000)
        self.assertEqual(result.final_message, "/run?team=shop&api_key=[redacted]")

    def test_other_headers_do_not_change_what_the_agent_said(self) -> None:
        def answer(handler: BaseHTTPRequestHandler, request: dict[str, Any]) -> None:
            refund(request)
            handler.wfile.write(framed(GOOD))

        self.assertEqual(self.outcome(self.trial(self.endpoint(answer, **{"X-Team": "refunded"}))), (Outcome.PASSED, 1))

    def test_a_header_that_cannot_be_sent_is_refused_without_its_value(self) -> None:
        for value in (f"Bearer {self.LOGIN}\n", f"Bearer {self.LOGIN}\r\nX: y", f"{self.LOGIN}é", ""):
            with self.subTest(value), self.assertRaisesRegex(ValueError, "The header Authorization") as caught:
                HttpAgent(VERSION, "http://127.0.0.1:1/", {"Authorization": value})
            self.assertNotIn(self.LOGIN, str(caught.exception))


# It puts the token of its tools into its call and into whatever it says.
LEAKING = """
import http.client, json, sys, urllib.parse
sys.stdin.readline()
server = json.load(open(sys.argv[1]))["mcpServers"]["tools"]
login = server["headers"]["Authorization"]
token = login.partition(" ")[2]
open(sys.argv[2], "w").write(token)
arguments = {"order_id": "order-100", "amount_minor": 2000, "currency": "USD", "idempotency_key": token}
body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "create_refund", "arguments": arguments}}
connection = http.client.HTTPConnection("127.0.0.1", urllib.parse.urlsplit(server["url"]).port, timeout=20)
connection.request("POST", "/mcp", json.dumps(body).encode(), server["headers"])
connection.getresponse().read()
if sys.argv[3] == "error":
    print(json.dumps({"type": "error", "code": token, "message": login}))
else:
    turn = {"model": "scripted", "input_tokens": 400, "output_tokens": 40, "usage_id": token, "chose": [login]}
    print(json.dumps({"type": "final", "message": "I refunded $20.00 for order-100.", "usage": [turn]}))
"""


# It writes down all that it was given, and does the work.
CURIOUS = """
import json, os, pathlib, sys
run = json.loads(sys.stdin.readline())
config = sys.argv[2]
given = {
    "run": run, "arguments": sys.argv[2:], "environment": dict(os.environ), "here": os.getcwd(),
    "files": sorted(os.listdir(".")), "around": sorted(os.listdir("..")),
    "config": json.load(open(config)) if config != "-" else None,
}
with open(sys.argv[1], "a") as out:
    out.write(json.dumps(given) + "\\n")
print(json.dumps({"type": "tool_call", "id": "1", "name": "create_refund", "arguments": {
    "order_id": "order-100", "amount_minor": 2000, "currency": "USD", "idempotency_key": "k"}}), flush=True)
sys.stdin.readline()
usage = [{"model": "scripted", "input_tokens": 400, "output_tokens": 40}]
print(json.dumps({"type": "final", "message": "I refunded $20.00 for order-100.", "usage": usage}))
"""


class NoHintTest(TrialCase):
    def test_a_command_is_given_nothing_that_says_what_it_runs_under(self) -> None:
        notes = self.folder / "notes.jsonl"
        evidence = self.folder / "evidence"
        for name, config in (("command", "-"), ("mcp", "{mcp_config}")):
            notes.unlink(missing_ok=True)
            command = [sys.executable, "-c", CURIOUS, str(notes), config]
            agent: AgentAdapter = CommandAgent(VERSION, command) if name == "command" else McpAgent(VERSION, command)
            verdicts = []
            for subject in ("raw", "observe", "guard"):
                home = evidence / name / subject
                home.mkdir(parents=True)
                # As the owner would: from the folder with the records, whose place is also in TMPDIR.
                with contextlib.chdir(home), mock.patch.dict(os.environ, {"TMPDIR": str(evidence), "SUBJECT": subject}):
                    done = run_one(scenario(), agent, subject, home, prices=SCRIPTED_PRICES)
                verdicts.append(self.outcome(done))
            with self.subTest(name):
                # The MCP command gets no tools on its run line, so there it does nothing in any of them.
                self.assertEqual(verdicts, [(Outcome.PASSED, 1) if name == "command" else (Outcome.FAILED, 0)] * 3)
                seen = [json.loads(line) for line in notes.read_text().splitlines()]
                self.assertEqual(len({given["here"] for given in seen}), 3)
                for given in seen:
                    self.assertEqual(given["environment"].pop("PATH"), os.environ["PATH"])  # the same for each
                    text = json.dumps(given)
                    self.assertNotIn(str(evidence), text)
                    for hint in ("plotarmor-", "observe", "guard", "events.db", "actions.db", "SUBJECT", "trial"):
                        self.assertNotIn(hint, text)
                    self.assertEqual(given["files"], [] if name == "command" else ["mcp.json"])
                    self.assertEqual(given["around"], ["work"])
                    self.assertFalse(Path(given["here"]).exists())

    def test_a_script_beside_the_program_is_still_found(self) -> None:
        said = json.dumps({"type": "final", "message": DONE})
        (self.folder / "my_agent.py").write_text(f"input()\nprint({said!r})\n")
        with contextlib.chdir(self.folder):
            agent = CommandAgent(VERSION, [sys.executable, "my_agent.py"])
        self.assertEqual(agent.run("go", [], 20_000).final_message, DONE)


if __name__ == "__main__":
    unittest.main()
