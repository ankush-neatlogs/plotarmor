from __future__ import annotations

import io
import json
import socket
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from http.client import HTTPConnection, HTTPResponse
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor import fixtures, server
from plotarmor.contract import ContractError, Run, RunResult
from tests.support import result_dict, run_dict

JSON = {"Content-Type": "application/json"}
POLICY = "default-src 'self'; frame-ancestors 'none'"
UI = {"index.html": b"<!doctype html>stand-in", "app.js": b"// stand-in", "style.css": b"/* */"}


class ServerTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.package = Path(folder.name)
        (self.package / "ui").mkdir()
        for name, content in UI.items():
            (self.package / "ui" / name).write_bytes(content)
        (self.package / "secret.txt").write_text("secret")
        self.files = self.patch("plotarmor.server.resources.files", return_value=self.package)
        self.check_run = self.patch(
            "plotarmor.engine.check_run", return_value=RunResult.from_dict(result_dict())
        )
        self.patch(
            "plotarmor.fixtures.load_sample",
            side_effect=lambda name: Run.from_dict(run_dict() | {"title": f"Sample {name}"}),
        )
        self.port = self.start()

    def patch(self, target: str, **kwargs: Any) -> mock.Mock:
        patcher = mock.patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def start(self, host: str = "127.0.0.1", run: Run | None = None) -> int:
        httpd = server.create_server(host, 0, run)
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join, 10)
        self.addCleanup(httpd.shutdown)
        return int(httpd.server_address[1])

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        port: int | None = None,
    ) -> tuple[HTTPResponse, bytes]:
        client = HTTPConnection("127.0.0.1", port or self.port, timeout=10)
        self.addCleanup(client.close)
        client.request(method, path, body, headers or {})
        response = client.getresponse()
        self.assertEqual(response.headers["Content-Security-Policy"], POLICY)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("Python", response.headers["Server"])
        return response, response.read()

    def raw(self, data: bytes, close: bool = True) -> tuple[int, dict[str, Any]]:
        """Send exact bytes, for requests that http.client refuses to build."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as client:
            client.sendall(data)
            if close:
                client.shutdown(socket.SHUT_WR)
            answer = b""
            while chunk := client.recv(65536):
                answer += chunk
        head, _, body = answer.partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(body)["error"]

    def assert_error(self, answer: tuple[HTTPResponse, bytes], status: int) -> dict[str, Any]:
        response, body = answer
        self.assertEqual(response.status, status, body)
        self.assertEqual(response.headers["Content-Type"], "application/json; charset=utf-8")
        data = json.loads(body)
        self.assertEqual(list(data), ["error"])
        self.assertEqual(set(data["error"]), {"message", "path"})
        self.assertTrue(data["error"]["message"])
        return data["error"]

    def assert_alive(self) -> None:
        self.assertEqual(self.request("GET", "/api/runs")[0].status, 200)

    def test_serves_the_three_ui_files(self) -> None:
        for path, name, kind in (
            ("/", "index.html", "text/html"),
            ("/?run=file", "index.html", "text/html"),
            ("/app.js", "app.js", "text/javascript"),
            ("/style.css", "style.css", "text/css"),
        ):
            with self.subTest(path):
                response, body = self.request("GET", path)
                self.assertEqual((response.status, body), (200, UI[name]))
                self.assertEqual(response.headers["Content-Type"], f"{kind}; charset=utf-8")

    def test_missing_ui_file_is_404(self) -> None:
        (self.package / "ui" / "app.js").unlink()
        self.assertIn("app.js", self.assert_error(self.request("GET", "/app.js"), 404)["message"])

    def test_other_paths_and_methods_never_reach_the_disk(self) -> None:
        for path in (
            "/index.html",
            "/ui/app.js",
            "/../secret.txt",
            "/%2e%2e/secret.txt",
            "/%2e%2e%2fsecret.txt",
            "/..%5csecret.txt",
            "/app.js/",
            "/app.js%00",
            "/api",
            "/api/runs/",
            "/api/runs/../../secret.txt",
            "/api/runs/%2e%2e/%2e%2e/secret.txt",
            "/api/runs/file",
            "/api/runs/none",
        ):
            with self.subTest(path):
                self.assert_error(self.request("GET", path), 404)
        for method, path, allow in (
            ("POST", "/", "GET"),
            ("PUT", "/app.js", "GET"),
            ("DELETE", "/api/runs/refund-recovered", "GET"),
            ("OPTIONS", "/api/check", "POST"),
            ("GET", "/api/check", "POST"),
            ("BREW", "/", "GET, POST"),
        ):
            with self.subTest(method=method, path=path):
                answer = self.request(method, path)
                self.assert_error(answer, 405)
                self.assertEqual(answer[0].headers["Allow"], allow)
        response, body = self.request("HEAD", "/")
        self.assertEqual((response.status, body), (405, b""))
        self.files.assert_not_called()

    def test_lists_runs_with_the_file_first(self) -> None:
        port = self.start(run=Run.from_dict(run_dict() | {"synthetic": False}))
        for used, names in ((self.port, [*fixtures.SAMPLES]), (port, ["file", *fixtures.SAMPLES])):
            response, body = self.request("GET", "/api/runs", port=used)
            runs = json.loads(body)["runs"]
            self.assertEqual((response.status, [run["name"] for run in runs]), (200, names))
        self.assertEqual(
            runs[:2],
            [
                {
                    "name": "file",
                    "title": "One refund, written once",
                    "verdict": "PASS",
                    "synthetic": False,
                },
                {
                    "name": "refund-recovered",
                    "title": "Sample refund-recovered",
                    "verdict": "PASS",
                    "synthetic": True,
                },
            ],
        )

    def test_checks_each_listed_run_once(self) -> None:
        for _ in range(3):
            self.request("GET", "/api/runs")
            self.request("GET", "/api/runs/refund-recovered")
        self.assertEqual(self.check_run.call_count, len(fixtures.SAMPLES))

    def test_request_without_a_version_is_400(self) -> None:
        with redirect_stderr(io.StringIO()) as log:
            status, error = self.raw(b"GET /api/runs\r\n\r\n")
        self.assertEqual((status, log.getvalue()), (400, ""), error)

    def test_returns_one_run(self) -> None:
        port = self.start(run=Run.from_dict(run_dict()))
        for name, title in (
            ("file", "One refund, written once"),
            ("refund-duplicate", "Sample refund-duplicate"),
        ):
            response, body = self.request("GET", f"/api/runs/{name}", port=port)
            expected = {
                "name": name,
                "title": title,
                "run": run_dict() | {"title": title},
                "result": result_dict(),
            }
            self.assertEqual((response.status, json.loads(body)), (200, expected))

    def test_checks_an_upload_and_stores_nothing(self) -> None:
        before = self.request("GET", "/api/runs")[1]
        run = run_dict() | {"title": "<b>Ünïcode</b>"}
        for kind in ("application/json", "application/json; charset=utf-8"):
            response, body = self.request(
                "POST", "/api/check", json.dumps(run).encode(), {"Content-Type": kind}
            )
            self.assertEqual(response.status, 200)
            self.assertEqual(
                json.loads(body),
                {"name": "upload", "title": run["title"], "run": run, "result": result_dict()},
            )
        self.assertEqual(self.request("GET", "/api/runs")[1], before)
        self.assert_error(self.request("GET", "/api/runs/upload"), 404)

    def test_bad_upload_says_where(self) -> None:
        wrong = run_dict()
        wrong["calls"][0]["status"] = "fine"
        for body, path in (
            (b"", "json"),
            (b"{", "json"),
            (b"\xff\xfe\xfd", "json"),
            (b'{"a": 1, "a": 2}', "json"),
            (b"[" * 200_000, "json"),
            (b"[" * 500 + b"]" * 500, "json"),
            (b"[]", "run"),
            (json.dumps(wrong).encode(), "run.calls[0].status"),
            (json.dumps(run_dict() | {"title": "\udc00"}).encode(), "run"),
        ):
            with self.subTest(body[:20]):
                error = self.assert_error(self.request("POST", "/api/check", body, JSON), 400)
                self.assertEqual(error["path"], path)
        self.assert_alive()

    def test_body_limit_and_content_type(self) -> None:
        full = json.dumps(run_dict()).encode().ljust(server.MAX_BODY_BYTES)
        self.assertEqual(self.request("POST", "/api/check", full, JSON)[0].status, 200)
        for extra in (1, 3 * server.MAX_BODY_BYTES):
            answer = self.request("POST", "/api/check", full + b" " * extra, JSON)
            self.assert_error(answer, 413)
        for headers in ({}, {"Content-Type": "text/plain"}, {"Content-Type": "junk"}):
            self.assert_error(self.request("POST", "/api/check", b"{}", headers), 415)
        self.assert_alive()

    def test_bad_lengths_and_requests(self) -> None:
        head = b"POST /api/check HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
        for data, status in (
            (head + b"\r\n{}", 411),
            (head + b"Transfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n", 411),
            (head + b"Content-Length: -1\r\n\r\n{}", 400),
            (head + b"Content-Length: +2\r\n\r\n{}", 400),
            (head + b"Content-Length: 2\r\nContent-Length: 3\r\n\r\n{}", 400),
            (head + b"Content-Length: 10\r\n\r\n{}", 400),
            (head + b"Content-Length: " + b"9" * 5000 + b"\r\n\r\n{}", 413),
            (b"garbage\r\n\r\n", 400),
            (b"GET /" + b"a" * 70_000 + b" HTTP/1.1\r\n\r\n", 400),
            (b"GET / HTTP/9.9\r\nHost: localhost\r\n\r\n", 400),
        ):
            with self.subTest(data[-60:]):
                self.assertEqual(self.raw(data)[0], status)
        self.assert_alive()

    def test_stalled_body_is_dropped_and_blocks_nobody(self) -> None:
        with mock.patch.object(server._Handler, "timeout", 0.3):
            head = b"POST /api/check HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as stalled:
                stalled.sendall(head + b"Content-Length: 100\r\n\r\n{")
                self.assert_alive()
                self.assertIn(b" 400 ", stalled.recv(65536).splitlines()[0])

    def test_host_header_must_be_loopback(self) -> None:
        for host in ("localhost", "LOCALHOST:1", "127.0.0.1:8765", "127.9.9.9", "[::1]:8765"):
            with self.subTest(host):
                self.assertEqual(self.request("GET", "/", headers={"Host": host})[0].status, 200)
        self.files.reset_mock()
        for host in ("evil.test", "localhost.evil.test", "127.0.0.1.evil.test", "10.0.0.1", "a@localhost", ""):
            with self.subTest(host):
                self.assert_error(self.request("GET", "/", headers={"Host": host}), 403)
        body = json.dumps(run_dict()).encode()
        answer = self.request("POST", "/api/check", body, JSON | {"Host": "evil.test"})
        self.assert_error(answer, 403)
        self.assertEqual(self.raw(b"GET / HTTP/1.1\r\n\r\n")[0], 403)
        two = b"GET / HTTP/1.1\r\nHost: localhost\r\nHost: evil.test\r\n\r\n"
        self.assertEqual(self.raw(two)[0], 403)
        self.files.assert_not_called()
        self.check_run.assert_not_called()

    def test_other_hosts_are_accepted_when_not_bound_to_loopback(self) -> None:
        port = self.start("0.0.0.0")
        answer = self.request("GET", "/", headers={"Host": "demo.test"}, port=port)
        self.assertEqual(answer[0].status, 200)

    def test_unexpected_failure_is_a_plain_500(self) -> None:
        # An invalid result is the engine's fault, not the caller's, so ContractError is a 500 here.
        body = json.dumps(run_dict()).encode()
        for failure in (RuntimeError("hidden"), ContractError("result", "hidden")):
            self.check_run.side_effect = failure
            for method, path, data in (("GET", "/api/runs", None), ("POST", "/api/check", body)):
                with self.subTest(failure=failure, path=path), redirect_stderr(io.StringIO()) as err:
                    answer = self.request(method, path, data, JSON)
                    self.assertIsNone(self.assert_error(answer, 500)["path"])
                    self.assertNotIn(b"hidden", answer[1])
                    self.assertIn("hidden", err.getvalue())
        self.check_run.side_effect = None
        self.assert_alive()


if __name__ == "__main__":
    unittest.main()
