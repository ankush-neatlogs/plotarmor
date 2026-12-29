"""The local UI and its JSON API. The routes and rules are in docs/contract.md."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import socketserver
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any

from plotarmor import engine, fixtures
from plotarmor.contract import ContractError, Run, loads

MAX_BODY_BYTES = 1024 * 1024

JSON_TYPE = "application/json; charset=utf-8"
CONTENT_POLICY = "default-src 'self'; frame-ancestors 'none'"
# The only files that can be served. A request path is looked up here and never joined to a folder.
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
_HOST = re.compile(r"(?:\[([^\[\]]+)\]|([^:\[\]]+))(?::[0-9]{1,5})?")


def parse_run(raw: bytes) -> Run:
    """Read a run from untrusted bytes. Raises ContractError for anything that is not a valid run."""
    return Run.from_dict(loads(raw))


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def create_server(host: str, port: int, run: Run | None = None) -> ThreadingHTTPServer:
    """Bind the server. The caller runs serve_forever() and server_close()."""
    return _Server(host, port, run)


class _HttpError(Exception):
    def __init__(
        self, status: int, message: str, path: str | None = None, allow: str | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.path = path
        self.allow = allow


class _Server(ThreadingHTTPServer):
    request_queue_size = 128  # a browser asks for many files at once, and the default of 5 drops some of them
    def __init__(self, host: str, port: int, run: Run | None) -> None:
        self.run = run
        self.reports: dict[str, dict[str, Any]] = {}
        self.reports_lock = threading.Lock()
        self.address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
        super().__init__((host, port), _Handler)
        self.loopback = is_loopback(str(self.server_address[0]))

    def server_bind(self) -> None:
        # HTTPServer.server_bind() also looks up the host's full name, which can query DNS.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = str(self.server_address[0]), self.server_address[1]

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exception(), (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)

    def report(self, name: str) -> dict[str, Any] | None:
        """The report for a listed run. These runs never change, so each is checked once."""
        with self.reports_lock:
            if name not in self.reports:
                if name == "file" and self.run is not None:
                    self.reports[name] = _report(name, self.run)
                elif name in fixtures.SAMPLES:
                    self.reports[name] = _report(name, fixtures.load_sample(name))
            return self.reports.get(name)


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    timeout = 10  # seconds of silence before a stalled client is dropped

    def handle(self) -> None:
        super().handle()
        # Closing with unread input resets the connection, and the client can lose the answer. Read
        # what is left, for a short time only.
        deadline = time.monotonic() + 2
        try:
            self.connection.shutdown(socket.SHUT_WR)
            while (left := deadline - time.monotonic()) > 0:
                self.connection.settimeout(left)
                if not self.connection.recv(65536):
                    break
        except OSError:
            pass

    def _handle(self) -> None:
        try:
            content_type, body = self._route()
        except _HttpError as exc:
            self._send_error(exc)
        except Exception:
            traceback.print_exc()
            self._send_error(_HttpError(500, "PlotArmor failed to answer this request"))
        else:
            self._send(200, content_type, body)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _handle

    def _route(self) -> tuple[str, bytes]:
        if self.request_version == "HTTP/0.9":
            raise _HttpError(400, "The request is not valid HTTP")  # it has no headers to check
        if self.server.loopback:
            self._check_host()
        path = self.path.partition("?")[0]
        name = path.removeprefix("/api/runs/")
        known = path in STATIC or path in ("/api/runs", "/api/check") or name != path
        if not known:
            raise _HttpError(404, "There is nothing at this address")
        allowed = "POST" if path == "/api/check" else "GET"
        if self.command != allowed:
            raise _HttpError(405, f"Use {allowed} for this address", allow=allowed)

        if path in STATIC:
            file, content_type = STATIC[path]
            try:
                return content_type, resources.files("plotarmor").joinpath("ui", file).read_bytes()
            except FileNotFoundError:
                raise _HttpError(404, f"The UI file {file} is not installed") from None
        if path == "/api/runs":
            return JSON_TYPE, _json({"runs": self._list_runs()})
        if path == "/api/check":
            try:
                run = parse_run(self._read_body())
            except ContractError as exc:
                raise _HttpError(400, exc.message, exc.path) from exc
            return JSON_TYPE, _json(_report("upload", run))
        report = self.server.report(name)
        if report is None:
            raise _HttpError(404, "There is no run with this name")
        return JSON_TYPE, _json(report)

    def _check_host(self) -> None:
        """Stop a web page from reaching this server through a DNS name that points to loopback."""
        hosts = self.headers.get_all("Host", [])
        match = _HOST.fullmatch(hosts[0].strip()) if len(hosts) == 1 else None
        if match is None or not is_loopback(match[1] or match[2]):
            raise _HttpError(403, "The Host header must name this computer, such as 127.0.0.1")

    def _list_runs(self) -> list[dict[str, Any]]:
        runs = []
        for name in ("file", *fixtures.SAMPLES):
            report = self.server.report(name)
            if report is not None:
                verdict, synthetic = report["result"]["verdict"], report["run"]["synthetic"]
                runs.append(
                    {"name": name, "title": report["title"], "verdict": verdict, "synthetic": synthetic}
                )
        return runs

    def _read_body(self) -> bytes:
        if self.headers.get_content_type() != "application/json":
            raise _HttpError(415, "Content-Type must be application/json")
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or not lengths:
            raise _HttpError(411, "Send the body with a Content-Length")
        value = lengths[0].strip()
        if len(lengths) > 1 or not (value.isascii() and value.isdigit()):
            raise _HttpError(400, "Content-Length must be one whole number")
        # int() refuses very long digit strings, so rule them out by length first.
        if len(value) > 15 or int(value) > MAX_BODY_BYTES:
            raise _HttpError(413, f"The body must be at most {MAX_BODY_BYTES} bytes")
        try:
            body = self.rfile.read(int(value))
        except OSError:
            body = b""
        if len(body) != int(value):
            raise _HttpError(400, "The body ended before its Content-Length")
        return body

    def _send(self, status: int, content_type: str, body: bytes, allow: str | None = None) -> None:
        self.request_version = "HTTP/1.0"  # after a bad request line, the default omits all headers
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CONTENT_POLICY)
        self.send_header("X-Content-Type-Options", "nosniff")
        if allow:
            self.send_header("Allow", allow)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_error(self, exc: _HttpError) -> None:
        body = _json({"error": {"message": exc.message, "path": exc.path}})
        self._send(exc.status, JSON_TYPE, body, exc.allow)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Answer requests that http.server refuses itself, in the documented form."""
        if code == 501:
            self._send_error(_HttpError(405, "This method is not supported", allow="GET, POST"))
        else:
            self._send_error(_HttpError(400, "The request is not valid HTTP"))

    def version_string(self) -> str:
        return "PlotArmor"

    def log_message(self, format: str, *args: Any) -> None:
        """Requests are not logged. Unexpected failures print a traceback instead."""


def _report(name: str, run: Run) -> dict[str, Any]:
    result = engine.check_run(run)
    return {"name": name, "title": run.title, "run": run.to_dict(), "result": result.to_dict()}


def _json(value: Any) -> bytes:
    return json.dumps(value, allow_nan=False).encode()
