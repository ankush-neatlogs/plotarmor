"""Calls to the PlotArmor service over HTTP, with the standard library only.

A call never waits longer than `timeout` seconds for the service. One thread keeps one connection open,
so a call costs one round trip and no new TLS handshake.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import threading
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

from plotarmor.canonical import canonical_json
from plotarmor.contract import ContractError
from plotarmor.interfaces import Conflict

# The other end closed a kept connection, as a server does with one that was idle for a while.
_GONE = (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class ServiceError(Exception):
    """The service did not do what was asked. `status` is None if it did not answer at all, and `code`
    is the code of its error, such as `no_key`."""

    def __init__(self, message: str, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.status, self.code = status, code


class Client:
    """`url` is where the service is, such as `https://plotarmor.example.com`, and `key` an API key
    of the project. It is safe to share between threads, and a forked process connects again."""

    def __init__(self, url: str, key: str, *, timeout: float = 1.5) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"the address of the service must start with http:// or https://, not {url!r}")
        if not key or key != key.strip() or not key.isascii() or not key.isprintable():
            raise ValueError("the key of the service is empty or holds characters that a key cannot have")
        self.url = f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"
        self.timeout = timeout
        self._secure, self._host, self._port = parts.scheme == "https", parts.hostname, parts.port
        self._base = parts.path.rstrip("/")
        self._headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        self._local = threading.local()
        self._open: list[http.client.HTTPConnection] = []  # of all threads, for `close`
        self._scope: tuple[str, str] | None = None

    def __repr__(self) -> str:  # never the key
        return f"Client({self.url!r})"

    def close(self) -> None:
        """Close the connections of all threads. A later call opens a new one."""
        while self._open:
            self._open.pop().close()

    @property
    def org_id(self) -> str:
        """The organization of the key. The service is asked once."""
        return self._whose()[0]

    @property
    def project_id(self) -> str:
        return self._whose()[1]

    def _whose(self) -> tuple[str, str]:
        if self._scope is None:
            found = self.get("/v1/key")
            self._scope = (found["org_id"], found["project_id"])
        return self._scope

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = urlencode({name: value for name, value in (params or {}).items() if value is not None})
        return self._send("GET", f"{path}?{query}" if query else path, None)

    def post(self, path: str, body: Any) -> Any:
        return self._send("POST", path, canonical_json(body).encode())

    def _send(self, method: str, path: str, body: bytes | None) -> Any:
        deadline = time.monotonic() + self.timeout
        try:
            status, text = self._exchange(method, self._base + path, body, deadline)
        except (OSError, http.client.HTTPException) as exc:
            self._forget()
            why = "did not answer in time" if isinstance(exc, TimeoutError) else type(exc).__name__
            raise ServiceError(f"the PlotArmor service at {self.url} cannot be reached: {why}") from exc
        try:
            answer = json.loads(text)
        except ValueError:
            answer = None
        if 200 <= status < 300 and answer is not None:
            return answer
        error = answer.get("error") if isinstance(answer, dict) else None
        error = error if isinstance(error, dict) else {}
        code, message = error.get("code"), error.get("message") or f"the service answered {status}"
        if code == "invalid" and isinstance(error.get("path"), str) and isinstance(error.get("problem"), str):
            raise ContractError(error["path"], error["problem"])
        if code == "ended":
            raise ValueError(message)
        if code == "conflict":
            raise Conflict(message)
        raise ServiceError(f"the PlotArmor service at {self.url} refused the call: {message}", status, code)

    def _exchange(self, method: str, path: str, body: bytes | None, deadline: float) -> tuple[int, bytes]:
        kept = self._connection(deadline)
        fresh = kept.sock is None
        try:
            return self._once(kept, method, path, body)
        except _GONE:
            self._forget()
            if fresh:
                raise
        # Whether or not the service saw the first try, a second one is safe: an action that is claimed
        # twice waits for itself, and an event that is sent twice is stored once.
        return self._once(self._connection(deadline), method, path, body)

    def _once(
        self, connection: http.client.HTTPConnection, method: str, path: str, body: bytes | None
    ) -> tuple[int, bytes]:
        connection.request(method, path, body=body, headers={**self._headers, **_trace_header()})
        response = connection.getresponse()
        return response.status, response.read()

    def _connection(self, deadline: float) -> http.client.HTTPConnection:
        """The connection of this thread, with the time that is left as its timeout."""
        left = max(deadline - time.monotonic(), 0.001)
        kept: http.client.HTTPConnection | None = getattr(self._local, "connection", None)
        if kept is None or self._local.pid != os.getpid():
            kind = http.client.HTTPSConnection if self._secure else http.client.HTTPConnection
            if getattr(self._local, "pid", os.getpid()) != os.getpid():
                self._open = []  # those of the parent process, which are not ours to close
            kept = self._local.connection = kind(self._host, self._port, timeout=left)
            self._local.pid = os.getpid()
            self._open.append(kept)
        kept.timeout = left
        if kept.sock is not None:
            kept.sock.settimeout(left)
        return kept

    def _forget(self) -> None:
        kept: http.client.HTTPConnection | None = getattr(self._local, "connection", None)
        self._local.connection = None
        # The connection of a parent process is left alone: closing it would end it for the parent.
        if kept is not None and self._local.pid == os.getpid():
            kept.close()
            if kept in self._open:
                self._open.remove(kept)


def _trace_header() -> dict[str, str]:
    """The span that the program is in, so that the spans of the service belong to the same trace. Only a
    program that has loaded OpenTelemetry itself has one: it is never imported here."""
    trace = sys.modules.get("opentelemetry.trace")
    if trace is None:
        return {}
    try:
        now = trace.get_current_span().get_span_context()
        return {"traceparent": f"00-{now.trace_id:032x}-{now.span_id:016x}-{now.trace_flags:02x}"} if now.is_valid else {}
    except Exception:  # noqa: BLE001 - a trace is never worth a failed call
        return {}
