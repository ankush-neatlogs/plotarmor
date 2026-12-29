"""The adapter for an agent that runs behind an HTTP endpoint."""

from __future__ import annotations

import http.client
import io
import json
import re
import socket
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

from plotarmor.agents.command import MAX_LINE_BYTES, _decode, _parse_error, _parse_final
from plotarmor.agents.stopping import Runs, Stop, ended
from plotarmor.agents.tool_server import ToolServer
from plotarmor.interfaces import AgentTool
from plotarmor.schema import AgentResult, AgentVersion, ErrorInfo, ExitStatus

MAX_ANSWER_BYTES = MAX_LINE_BYTES
CONNECT_SECONDS = 5.0  # the endpoint is on this computer
CLOSE_SECONDS = 1.0  # for an endpoint that keeps the connection open, although it was asked to close it
_REDACTED = "[redacted]"
_PRIVATE = re.compile("auth|cookie|credential|key|pass|secret|session|token", re.IGNORECASE)


class HttpAgent:
    """Send the message to `url` in one POST, and take the answer to it as the answer of the agent.

    The request names the tools and an address on this computer where the agent calls them. So the
    endpoint must run on this computer too. `headers` go with the request, such as a login. A login is
    never part of a result, also if the endpoint repeats it.
    """

    def __init__(self, version: AgentVersion, url: str, headers: Mapping[str, str] | None = None) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("url must be a full address, such as http://127.0.0.1:8000/run.")
        self._version, self._headers = version, dict(headers or {})
        for name, value in self._headers.items():
            # Said here and without the value: later it would end up in the record of a run.
            if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
                raise ValueError("headers has a name that HTTP does not allow.")
            if not re.fullmatch(r"[\x21-\x7e]([\x20-\x7e\t]*[\x21-\x7e])?", value):
                raise ValueError(f"The header {name} has a value that HTTP does not allow, such as with a line break.")
        self._parts, self._port = parts, parts.port
        self._private = _private(self._headers)
        self._runs = Runs()

    def version(self) -> AgentVersion:
        return self._version

    def stop(self) -> None:
        self._runs.stop()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        ends_at = time.monotonic() + deadline_ms / 1000
        with self._runs.one() as stopped:
            if deadline_ms <= 0:
                return self._ended(ExitStatus.TIMED_OUT)
            with ToolServer(tools, ends_at) as server:
                stopped.then(server.end_calls)
                result = self._ask(message, server, ends_at, stopped)
                return ended(result, server.finish(), stopped.is_set())

    def _ask(self, message: str, server: ToolServer, ends_at: float, stopped: Stop) -> AgentResult:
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
        exchange = _Exchange(self._parts.scheme, str(self._parts.hostname), self._port, ends_at)
        outcome: list[AgentResult] = []

        def work() -> None:
            try:
                outcome.append(self._read(*exchange.send(self._path(), body, self._headers)))
            except _BadAnswer as error:
                outcome.append(self._failed("malformed_result", str(error)))
            except (OSError, http.client.HTTPException, ValueError) as error:
                # Only the kind: the text of such an error can hold what was sent.
                outcome.append(self._failed("no_answer", f"The endpoint gave no answer: {type(error).__name__}."))

        worker = threading.Thread(target=work, name="plotarmor-http-agent", daemon=True)
        worker.start()
        stopped.then(exchange.hang_up)
        worker.join(max(0.0, ends_at - time.monotonic()))
        late = worker.is_alive() or time.monotonic() >= ends_at
        exchange.hang_up()
        worker.join(CLOSE_SECONDS)
        if stopped.is_set():
            return self._ended(ExitStatus.STOPPED)
        return self._ended(ExitStatus.TIMED_OUT) if late else outcome[0]

    def _path(self) -> str:
        return (self._parts.path or "/") + (f"?{self._parts.query}" if self._parts.query else "")

    def _read(self, status: int, data: bytes) -> AgentResult:
        try:
            answer = _decode(data.decode("utf-8"))
        except ValueError:
            answer = None
        if answer is not None and isinstance(answer.get("error"), dict):
            error = _parse_error(answer["error"])
            if isinstance(error, ErrorInfo):
                return self._failed(error.code, error.message)
        if status != 200:
            return self._failed("http_status", f"The endpoint answered with status {status}.")
        if answer is None:
            return self._failed("malformed_result", "The endpoint sent an answer that is not one JSON object.")
        final: Any = "The endpoint sent an error without a code and a message." if "error" in answer else _parse_final(answer)
        if isinstance(final, str):
            return self._failed("malformed_result", final)
        message, usage = final
        if usage is not None:
            usage = tuple(replace(turn, model=self._clean(turn.model)) for turn in usage)
        return AgentResult(ExitStatus.COMPLETED, self._version, self._clean(message), usage)

    def _clean(self, text: str) -> str:
        for value in self._private:
            text = text.replace(value, _REDACTED)
        return text

    def _ended(self, status: ExitStatus) -> AgentResult:
        return AgentResult(status, self._version, None, None)

    def _failed(self, code: str, message: str) -> AgentResult:
        error = ErrorInfo(self._clean(code), self._clean(message))
        return AgentResult(ExitStatus.FAILED, self._version, None, None, error)


def _private(headers: Mapping[str, str]) -> list[str]:
    """What must not come back in a result: the values of a login, whole and without `Bearer`."""
    found = set()
    for name, value in headers.items():
        if _PRIVATE.search(name):
            found |= {value, value.partition(" ")[2].strip()}
    return sorted(found - {""}, key=len, reverse=True)


# --- One request and its answer -------------------------------------------------------------------------


class _BadAnswer(Exception):
    """The answer is not complete, or not alone."""


class _Reader(io.BufferedReader):
    """HTTPResponse closes its file at the end of the answer. What comes after that must still be seen."""

    def close(self) -> None:
        pass

    def flush(self) -> None:
        pass


class _Exchange:
    """One POST. `hang_up` ends it from another thread, wherever it is."""

    def __init__(self, scheme: str, host: str, port: int | None, ends_at: float) -> None:
        kind = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        self._ends_at = ends_at
        self._connection = kind(host, port, timeout=min(CONNECT_SECONDS, max(0.001, self._left())))
        self._lock = threading.Lock()
        self._over = False
        self._socket: socket.socket | None = None

    def _left(self) -> float:
        return self._ends_at - time.monotonic()

    def hang_up(self) -> None:
        with self._lock:
            self._over = True
            if self._socket is not None:
                _shut(self._socket)

    def send(self, path: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        """The status and the whole body."""
        try:
            self._connection.connect()
            with self._lock:
                if self._over:  # nothing is sent after a stop
                    raise ConnectionAbortedError
                self._socket = sock = self._connection.sock
            sock.settimeout(max(0.001, self._left()))
            fixed = {"accept", "connection", "content-length", "content-type", "transfer-encoding"}
            given = {name: value for name, value in headers.items() if name.lower() not in fixed}
            ours = {"Accept": "application/json", "Content-Type": "application/json", "Connection": "close"}
            self._connection.request("POST", path, body, {**given, **ours})
            return self._receive(sock)
        finally:
            with self._lock:
                self._socket = None
            self._connection.close()

    def _receive(self, sock: socket.socket) -> tuple[int, bytes]:
        raw = sock.makefile("rb", buffering=0)
        try:
            reader = _Reader(raw)  # type: ignore[arg-type]
            response = http.client.HTTPResponse(_File(reader), method="POST")  # type: ignore[arg-type]
            response.begin()
            chunked, lengths = response.chunked, response.headers.get_all("Content-Length", [])
            if lengths and (chunked or len(lengths) > 1 or response.length is None):
                raise _BadAnswer("The endpoint does not say clearly how long its answer is.")
            wanted = response.length
            data = b"" if wanted is not None and wanted > MAX_ANSWER_BYTES else response.read(MAX_ANSWER_BYTES + 1)
            if len(data) > MAX_ANSWER_BYTES or (wanted or 0) > MAX_ANSWER_BYTES:
                raise _BadAnswer("The endpoint sent more than the limit.")
            if wanted is not None and len(data) != wanted:
                raise _BadAnswer("The answer of the endpoint was cut off.")
            # Without a length, the end of the connection is the end. A JSON object that was cut off there
            # cannot be read, so `_read` notices that.
            sock.settimeout(max(0.001, min(CLOSE_SECONDS, self._left())))
            try:
                more = reader.read(1)
            except OSError:  # it did not close, or not cleanly, and said nothing more
                more = b""
            if more:
                raise _BadAnswer("The endpoint sent something after its answer.")
            return response.status, data
        except http.client.IncompleteRead as error:
            raise _BadAnswer("The answer of the endpoint was cut off.") from error
        finally:
            raw.close()


class _File:
    """What HTTPResponse needs of a socket."""

    def __init__(self, reader: _Reader) -> None:
        self._reader = reader

    def makefile(self, *_: Any) -> _Reader:
        return self._reader


def _shut(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # it has ended by itself
