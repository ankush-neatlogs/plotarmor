"""The tools of one run on a local HTTP address, for an agent in another process.

`mcp_url` speaks MCP over Streamable HTTP, in the current revision and in those with a handshake.
`call_url` is the same without a protocol: it takes `{"name", "arguments"}`, and answers with
`{"ok": true, "result"}` or `{"ok": false, "error": {"type", "message"}}`.

The address is open to this computer only, and only with the token of the run. Once the run is over, no
call reaches a tool any more. One that has started goes on, because Python cannot stop it safely.
"""

from __future__ import annotations

import base64
import binascii
import contextvars
import hmac
import json
import secrets
import socket
import threading
import time
from collections.abc import Iterable, Sequence
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self

from plotarmor.agents.private import Private
from plotarmor.contract import ContractError, loads
from plotarmor.interfaces import AgentTool

MODERN = "2026-07-28"
HANDSHAKE = ("2025-11-25", "2025-06-18", "2025-03-26")  # newest first
MAX_BODY_BYTES = 10_000_000
IDLE_SECONDS = 60.0
HANG_UP_SECONDS = 0.5

_META = "io.modelcontextprotocol/"
_SERVER = {"name": "tools", "version": "1"}  # the agent need not know who tests it
_CAPABILITIES: dict[str, Any] = {"tools": {}}


class _Refused(Exception):
    """A request that the protocol does not allow, with the answer to it."""

    def __init__(self, status: int, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.error = {"code": code, "message": message, **({} if data is None else {"data": data})}


class ToolServer:
    """Use it with `with`. Start it where the tools belong: a call sees the context variables of that
    place, so a tool that Armor has wrapped is recorded in the active run."""

    def __init__(self, tools: Sequence[AgentTool], ends_at: float, login: Iterable[str] = ()) -> None:
        """`ends_at` is the deadline by `time.monotonic()`. `login` holds what else the agent was given and
        must not leave in the records, besides the token."""
        self._tools = {tool.name: tool for tool in tools}
        self._ends_at = ends_at
        self._calls = threading.Condition()  # guards the three below
        self._over = self._hurry = False
        self._open = 0
        self._context = contextvars.copy_context()
        self.token = secrets.token_urlsafe(24)
        self.private = Private([f"Bearer {self.token}", self.token, *login])
        self._http = _Http(("127.0.0.1", 0), _Handler)
        self._http.tools = self
        self._thread = threading.Thread(target=self._http.serve_forever, args=(0.05,), daemon=True)
        base = f"http://127.0.0.1:{self._http.server_address[1]}"
        self.mcp_url, self.call_url = f"{base}/mcp", f"{base}/call"

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.end_calls()
        self._http.shutdown()
        self._thread.join()
        self._http.server_close()
        self._http.hang_up()

    def end_calls(self) -> None:
        """No call that comes from now on reaches a tool, and `finish` does not wait any longer."""
        with self._calls:
            self._over = self._hurry = True
            self._calls.notify_all()

    def finish(self) -> bool:
        """The agent has ended. Start no call any more, and wait for those that have started, until the
        deadline. False if one still runs: it can write after the run, so the run did not end well."""
        with self._calls:
            self._over = True
            left = max(0.0, self._ends_at - time.monotonic())
            self._calls.wait_for(lambda: self._open == 0 or self._hurry, left)
            return self._open == 0

    def described(self) -> list[dict[str, Any]]:
        return [
            {"name": tool.name, "description": tool.description, "input_schema": dict(tool.input_schema)}
            for tool in self._tools.values()
        ]

    # --- Calling ---------------------------------------------------------------------------------------

    def call(self, name: Any, arguments: Any) -> dict[str, Any]:
        tool = self._tools.get(name) if isinstance(name, str) else None
        if tool is None:
            return _failed("UnknownTool", f"There is no tool {name}.")
        if not isinstance(arguments, dict):
            return _failed("InvalidArguments", "The arguments must be an object.")
        with self._calls:  # from here on, `finish` knows of this call
            if self._over or time.monotonic() >= self._ends_at:
                return _failed("RunEnded", "The run is over. The tool was not called.")
            self._open += 1
        try:
            # What the agent sends is recorded, and with it a login that it has put in.
            cleaned = self.private.clean(arguments)
            result = self._context.copy().run(lambda: tool.call(**cleaned))
            json.dumps(result, allow_nan=False)
        except Exception as error:  # noqa: BLE001 - the agent gets it, as it would in one process
            return _failed(type(error).__name__, str(error))
        finally:
            with self._calls:
                self._open -= 1
                self._calls.notify_all()
        return {"ok": True, "result": result}

    def mcp(self, message: Any, headers: Message) -> tuple[int, dict[str, Any] | None]:
        """The HTTP status and the answer to one message."""
        if not isinstance(message, dict) or not isinstance(message.get("method"), str):
            return 400, _error(None, {"code": -32600, "message": "Send one request or notification."})
        if "id" not in message:
            return 202, None
        id, method, params = message["id"], message["method"], message.get("params")
        params = params if isinstance(params, dict) else {}
        try:
            modern = _check(method, params, headers)
            result = self._result(method, params, modern)
        except _Refused as exc:
            return exc.status, _error(id, exc.error)
        if modern:
            result = {"resultType": "complete", "_meta": {f"{_META}serverInfo": _SERVER}, **result}
        return 200, {"jsonrpc": "2.0", "id": id, "result": result}

    def _result(self, method: str, params: dict[str, Any], modern: bool) -> dict[str, Any]:
        fresh = {"ttlMs": 0, "cacheScope": "private"} if modern else {}
        if method == "tools/list":
            named = [
                {"name": t.name, "description": t.description, "inputSchema": dict(t.input_schema)}
                for t in self._tools.values()
            ]
            return {"tools": named, **fresh}
        if method == "tools/call":
            if params.get("name") not in self._tools:
                raise _Refused(200, -32602, f"Unknown tool: {params.get('name')}")
            arguments = params.get("arguments")
            return _as_mcp(self.call(params["name"], {} if arguments is None else arguments))
        if modern and method == "server/discover":
            return {"supportedVersions": [MODERN], "capabilities": _CAPABILITIES, **fresh}
        if not modern and method == "initialize":
            asked = params.get("protocolVersion")
            version = asked if asked in HANDSHAKE else HANDSHAKE[0]
            return {"protocolVersion": version, "capabilities": _CAPABILITIES, "serverInfo": _SERVER}
        if not modern and method == "ping":
            return {}
        raise _Refused(404 if modern else 200, -32601, f"Method not found: {method}")


def _check(method: str, params: dict[str, Any], headers: Message) -> bool:
    """Whether the request is of the current revision. Its headers must then say the same as its body."""
    meta = params.get("_meta")
    meta = meta if isinstance(meta, dict) else {}
    version, header = meta.get(f"{_META}protocolVersion"), headers.get("MCP-Protocol-Version")
    if version is None and header != MODERN:
        return False
    if version is None or f"{_META}clientCapabilities" not in meta:
        raise _Refused(400, -32602, "The _meta of the request lacks protocolVersion or clientCapabilities.")
    wanted = {"MCP-Protocol-Version": version, "Mcp-Method": method}
    if method == "tools/call":
        wanted["Mcp-Name"] = params.get("name")
    for name, value in wanted.items():
        if _decoded(headers.get(name)) != value:
            raise _Refused(400, -32020, f"Header mismatch: {name} does not say the same as the body.")
    if version != MODERN:
        data = {"supported": [MODERN, *HANDSHAKE], "requested": version}
        raise _Refused(400, -32022, "Unsupported protocol version", data)
    return True


def _decoded(value: str | None) -> str | None:
    if value is None or not (value.startswith("=?base64?") and value.endswith("?=")):
        return value
    try:
        return base64.b64decode(value[9:-2], validate=True).decode()
    except (binascii.Error, ValueError):
        return None


def _as_mcp(answer: dict[str, Any]) -> dict[str, Any]:
    if not answer["ok"]:
        error = answer["error"]
        return {"content": [{"type": "text", "text": f"{error['type']}: {error['message']}"}], "isError": True}
    value = answer["result"]
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": False}
    return {**out, "structuredContent": value} if isinstance(value, dict) else out


def _failed(kind: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"type": kind, "message": message}}


def _error(id: Any, error: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id, "error": error}


class _Http(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False  # a tool that still runs must not hold the end of the run
    tools: ToolServer

    def __init__(self, *args: Any) -> None:
        self._lock = threading.Lock()
        self._connections: dict[socket.socket, threading.Thread] = {}
        super().__init__(*args)

    def process_request(self, request: Any, client_address: Any) -> None:
        worker = threading.Thread(target=self.process_request_thread, args=(request, client_address), daemon=True)
        with self._lock:
            self._connections[request] = worker
        worker.start()

    def shutdown_request(self, request: Any) -> None:
        with self._lock:
            self._connections.pop(request, None)
        super().shutdown_request(request)

    def hang_up(self) -> None:
        """End the connections that are left. An answer that is on its way may still go out first. Only a
        tool that has not returned keeps its thread."""
        with self._lock:
            left = dict(self._connections)
        ends_at = time.monotonic() + HANG_UP_SECONDS
        for how in (socket.SHUT_RD, socket.SHUT_RDWR):
            for connection in left:
                try:
                    connection.shutdown(how)
                except OSError:
                    pass  # it has just ended by itself
            for worker in left.values():
                worker.join(max(0.0, ends_at - time.monotonic()))
            ends_at += HANG_UP_SECONDS

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A client that has gone is no news."""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = IDLE_SECONDS
    server: _Http

    def do_POST(self) -> None:
        tools = self.server.tools
        given = self.headers.get("Authorization", "").encode()
        lengths = self.headers.get_all("Content-Length", [])
        length = lengths[0] if len(lengths) == 1 and "Transfer-Encoding" not in self.headers else ""
        if not hmac.compare_digest(given, f"Bearer {tools.token}".encode()):
            self._answer(401, None, close=True)
        elif self.headers.get("Origin") is not None:  # a web page, and none has business here
            self._answer(403, None, close=True)
        elif self.path not in ("/mcp", "/call"):
            self._answer(404, None, close=True)
        elif not (length.isascii() and length.isdigit()) or int(length) > MAX_BODY_BYTES:
            self._answer(413 if length.isdigit() else 411, None, close=True)
        else:
            body = self.rfile.read(int(length))
            if len(body) == int(length):
                self._handle(tools, body)
            else:  # the sender broke off, and what is here may not be what it wanted
                self._answer(400, None, close=True)

    def _handle(self, tools: ToolServer, body: bytes) -> None:
        try:
            message = loads(body)
        except ContractError as exc:
            text = f"The body is {exc.message}."
            wrong = _error(None, {"code": -32700, "message": text})
            if self.path == "/call":
                wrong = _failed("InvalidRequest", text)
            self._answer(400, wrong)
            return
        if self.path == "/mcp":
            self._answer(*tools.mcp(message, self.headers))
        elif isinstance(message, dict):
            self._answer(200, tools.call(message.get("name"), message.get("arguments", {})))
        else:
            self._answer(400, _failed("InvalidRequest", "The body must be an object."))

    def do_GET(self) -> None:
        self._answer(405, None, close=True)

    do_DELETE = do_GET

    def _answer(self, status: int, body: dict[str, Any] | None, *, close: bool = False) -> None:
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        if data:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if close:  # the body was not read, so nothing after it can be
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        pass
