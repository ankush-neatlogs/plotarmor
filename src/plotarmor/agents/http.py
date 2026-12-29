"""The adapter for an agent that runs behind an HTTP endpoint."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from plotarmor.agents.command import MAX_LINE_BYTES, POLL_SECONDS, _decode, _parse_error, _parse_final
from plotarmor.agents.tool_server import ToolServer
from plotarmor.interfaces import AgentTool
from plotarmor.schema import AgentResult, AgentVersion, ErrorInfo, ExitStatus

MAX_ANSWER_BYTES = MAX_LINE_BYTES


class HttpAgent:
    """Send the message to `url` in one POST, and take the answer to it as the answer of the agent.

    The request names the tools and an address on this computer where the agent calls them. So the
    endpoint must run on this computer too. `headers` go with the request, such as a login.
    """

    def __init__(self, version: AgentVersion, url: str, headers: Mapping[str, str] | None = None) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("url must be a full address, such as http://127.0.0.1:8000/run.")
        self._version, self._headers = version, dict(headers or {})
        self._parts, self._port = parts, parts.port
        self._stopped = threading.Event()
        self._lock = threading.Lock()
        self._server: ToolServer | None = None

    def version(self) -> AgentVersion:
        return self._version

    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            server = self._server
        if server is not None:
            server.end_calls()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        self._stopped.clear()
        if deadline_ms <= 0:
            return self._ended(ExitStatus.TIMED_OUT)
        ends_at = time.monotonic() + deadline_ms / 1000
        with ToolServer(tools, ends_at) as server:
            with self._lock:
                self._server = server
            try:
                return self._ask(message, server, ends_at)
            finally:
                with self._lock:
                    self._server = None

    def _ask(self, message: str, server: ToolServer, ends_at: float) -> AgentResult:
        request = {
            "message": message,
            "tools": server.described(),
            "call_url": server.call_url,
            "mcp_url": server.mcp_url,
            "token": server.token,
            "deadline_ms": max(1, int((ends_at - time.monotonic()) * 1000)),
        }
        try:
            body = json.dumps(request, allow_nan=False).encode()
        except (TypeError, ValueError, RecursionError) as error:
            return self._failed("invalid_input", f"The run input is not valid JSON: {error}.")
        kind = http.client.HTTPSConnection if self._parts.scheme == "https" else http.client.HTTPConnection
        connection = kind(str(self._parts.hostname), self._port, timeout=max(0.001, ends_at - time.monotonic()))
        outcome: list[AgentResult] = []
        done = threading.Event()

        def exchange() -> None:
            try:
                outcome.append(self._exchange(connection, body))
            except (OSError, http.client.HTTPException, ValueError) as error:
                text = f"The endpoint gave no answer: {type(error).__name__}: {error}."
                outcome.append(self._failed("no_answer", text))
            finally:
                done.set()

        threading.Thread(target=exchange, daemon=True).start()
        try:
            while not done.wait(max(0.0, min(POLL_SECONDS, ends_at - time.monotonic()))):
                if self._stopped.is_set() or time.monotonic() >= ends_at:
                    break
        finally:
            _hang_up(connection)
        if self._stopped.is_set():
            return self._ended(ExitStatus.STOPPED)
        if not done.is_set() or time.monotonic() >= ends_at:
            return self._ended(ExitStatus.TIMED_OUT)
        return outcome[0]

    def _exchange(self, connection: http.client.HTTPConnection, body: bytes) -> AgentResult:
        path = (self._parts.path or "/") + (f"?{self._parts.query}" if self._parts.query else "")
        headers = {"Accept": "application/json", **self._headers, "Content-Type": "application/json"}
        connection.request("POST", path, body, headers)
        response = connection.getresponse()
        data = response.read(MAX_ANSWER_BYTES + 1)
        if len(data) > MAX_ANSWER_BYTES:
            return self._failed("malformed_result", "The endpoint sent more than the limit.")
        try:
            answer = _decode(data.decode("utf-8"))
        except ValueError:
            answer = None
        if answer is not None and isinstance(answer.get("error"), dict):
            error = _parse_error(answer["error"])
            if isinstance(error, ErrorInfo):
                return AgentResult(ExitStatus.FAILED, self._version, None, None, error)
        if response.status != 200:
            return self._failed("http_status", f"The endpoint answered with status {response.status}.")
        if answer is None:
            return self._failed("malformed_result", "The endpoint sent an answer that is not a JSON object.")
        final: Any = "The endpoint sent an error without a code and a message." if "error" in answer else _parse_final(answer)
        if isinstance(final, str):
            return self._failed("malformed_result", final)
        return AgentResult(ExitStatus.COMPLETED, self._version, *final)

    def _ended(self, status: ExitStatus) -> AgentResult:
        return AgentResult(status, self._version, None, None)

    def _failed(self, code: str, message: str) -> AgentResult:
        return AgentResult(ExitStatus.FAILED, self._version, None, None, ErrorInfo(code, message))


def _hang_up(connection: http.client.HTTPConnection) -> None:
    """Wakes the thread that waits for the answer. The endpoint sees that nobody listens any more."""
    if connection.sock is not None:
        try:
            connection.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    connection.close()
