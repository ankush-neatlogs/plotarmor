"""`plotarmor show`: the web app over the records in one directory, on this machine only.

It answers the addresses of docs/architecture.md, section 10, that the web app reads. Records are read
from the files for every request, so what it shows is what is there.
"""

from __future__ import annotations

import json
import mimetypes
import os
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.cli.assess import TOOL_TESTER, as_json, given, load, title, verify
from plotarmor.cli.demo import DOCUMENT
from plotarmor.cli.records import (
    DirectoryEvents,
    DirectoryRecords,
    Unreadable,
    _belongs,
    _made_at,
    _read,
    id_of,
    scope_for,
)
from plotarmor.contract import ContractError, RunResult, loads
from plotarmor.schema import (
    ActionReceipt,
    Assessment,
    ClaimReceipt,
    DriftReport,
    Passport,
    UnverifiedCertificate,
)
from plotarmor.server import is_loopback

SCOPE = (ORGANIZATION, PROJECT)
_BUILT = (Path(__file__).parents[1] / "webapp", Path(__file__).parents[3] / "web" / "dist")
WEB = next((folder for folder in _BUILT if (folder / "index.html").is_file()), _BUILT[0])
_POLICY = "default-src 'self'; frame-ancestors 'none'"
_LISTS: dict[str, Any] = {
    "assessments": Assessment,
    "certificates": UnverifiedCertificate,
    "passports": Passport,
    "action-receipts": ActionReceipt,
    "drift-reports": DriftReport,
}
_ONE: dict[str, Any] = {"passport": Passport, "result": RunResult}


class NotThere(Exception):
    pass


class Shown:
    """The answers, without HTTP."""

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.records = DirectoryRecords(directory)
        self.directory = Path(directory)
        self.scope = scope_for(directory)

    def answer(self, method: str, path: str, query: Mapping[str, str]) -> Any:
        parts = [unquote(part) for part in path.removeprefix("/v1/").split("/")]
        match parts:
            case ["demo"] if method == "GET":
                return self._demo()
            case ["certificates", name] if method == "POST" and name.endswith(":verify"):
                return self._verify(name.removesuffix(":verify"))
            case _ if method != "GET":
                raise NotThere
            case ["runs", run_id, "events"]:
                events = DirectoryEvents(self.directory).read(*self.scope, run_id, 0)
                if not events:
                    raise NotThere
                return _page([event.to_dict() for event in events], query)
            case ["runs", run_id, "receipts"]:
                mine = [r.to_dict() for r in self.records.every(*self.scope, ClaimReceipt) if r.run_id == run_id]
                return _page(mine, query)
            case ["runs", run_id, part] if part in _ONE:
                return self._one(_ONE[part], run_id)
            case [name] if name in _LISTS:
                return self._listed(name, query)
            case ["assessments", assessment_id, "report"]:
                if (done := load(self.directory, assessment_id)) is None:
                    raise NotThere
                return as_json(done)
            case [name, record_id] if name in ("assessments", "certificates"):
                return self._one(_LISTS[name], record_id)
        raise NotThere

    def _listed(self, name: str, query: Mapping[str, str]) -> dict[str, Any]:
        kind = _LISTS[name]
        records: list[Any] = []
        damaged: list[dict[str, Any]] = []
        try:
            entries = self.records._entries(kind)
        except Unreadable as exc:
            entries = []
            damaged.append(_damaged(self.directory, self.directory / "records" / kind.__name__, exc))
        for path in entries:
            if path.suffix != ".json":
                continue
            try:
                found = _read(path, kind)
            except Unreadable as exc:
                damaged.append(_damaged(self.directory, path, exc))
                continue
            if found is not None and _belongs(*self.scope, found):
                if isinstance(found, Passport) and found.agent.name == TOOL_TESTER:
                    continue
                records.append(self._held(found) if isinstance(found, Assessment) else found)
        records.sort(key=lambda record: (_made_at(record), id_of(record)), reverse=True)
        values = [_damaged_value(item) for item in damaged] + [record.to_dict() for record in records]
        wanted = {k: v for k, v in query.items() if k not in ("cursor", "limit")}
        return _page([item for item in values if _unreadable(item) or all(_at(item, k) == v for k, v in wanted.items())], query)

    def _demo(self) -> Any:
        try:
            return loads((self.directory / DOCUMENT).read_bytes())
        except FileNotFoundError:
            raise NotThere from None

    def _one(self, kind: Any, record_id: str) -> Any:
        found = self.records.get(*self.scope, kind, record_id)
        if found is None:
            raise NotThere
        return (self._held(found) if isinstance(found, Assessment) else found).to_dict()

    def _held(self, assessment: Assessment) -> Assessment:
        try:
            done = load(self.directory, assessment.assessment_id)
        except (ContractError, KeyError, Unreadable):
            return assessment
        return assessment if done is None else done.assessment

    def _verify(self, certificate_id: str) -> Any:
        if (answer := verify(self.directory, certificate_id)) is None:
            raise NotThere
        return answer.to_dict()


def _damaged(directory: Path, path: Path, exc: Unreadable) -> dict[str, str]:
    try:
        name = path.relative_to(directory).as_posix()
    except ValueError:
        name = path.name
    return {"file": name, "message": "The record file cannot be read. Restore it from a backup or assess again."}


def _damaged_value(item: Mapping[str, str]) -> dict[str, Any]:
    return {"unreadable": True, **item}


def _unreadable(record: Any) -> bool:
    return isinstance(record, dict) and record.get("unreadable") is True


def _page(records: Sequence[Any], query: Mapping[str, str]) -> dict[str, Any]:
    try:
        start, limit = int(query.get("cursor", "0")), min(int(query.get("limit", "50")), 200)
        if start < 0 or limit < 1:
            raise ValueError
    except ValueError:
        raise ContractError("cursor", "is not valid. Start again from the first page") from None
    end = start + limit
    return {"records": records[start:end], "next_cursor": str(end) if end < len(records) else None}


def _at(record: Any, path: str) -> str | None:
    for part in path.split("."):
        record = record.get(part) if isinstance(record, dict) else None
    return None if record is None else record if isinstance(record, str) else json.dumps(record)


class _Server(ThreadingHTTPServer):
    # A page asks for up to 20 results at once. With the usual 5 places, a busy laptop turns some away, and
    # the page then says that the service cannot be reached.
    request_queue_size = 128


def create_server(directory: str | os.PathLike[str], port: int = 0, web: Path = WEB) -> ThreadingHTTPServer:
    """Bind to this machine only. The caller runs serve_forever() and server_close()."""
    shown = Shown(directory)
    # Looked up here once: a path from outside is never joined to a folder.
    files = {f"/{file.relative_to(web).as_posix()}": file for file in web.rglob("*") if file.is_file()}

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def _handle(self) -> None:
            try:
                answer = self._answer()
            except Exception as exc:  # noqa: BLE001 - a dropped connection would tell nobody what is wrong
                detail = " ".join(f"{type(exc).__name__}: {exc}".split())
                said = f"PlotArmor could not answer because of an error in itself or in this directory. {detail}"
                answer = 500, "application/json", _error(said)
            self._send(*answer)

        def _answer(self) -> tuple[int, str, bytes]:
            url = urlsplit(self.path)
            # A page on another site can make its own name lead to this machine.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if not is_loopback(host):
                return 403, "application/json", _error("Open this page by its address on this machine.")
            if url.path.startswith("/v1/"):
                return self._api(url.path, dict(parse_qsl(url.query)))
            if self.command == "GET" and "/index.html" in files:
                file = files.get(unquote(url.path), files["/index.html"])  # every other address is a page
                kind, body = mimetypes.guess_type(file.name)[0] or "application/octet-stream", file.read_bytes()
                if file == files["/index.html"] and (shown.directory / DOCUMENT).is_file():
                    body = body.replace(b"<html", b"<html data-demo", 1)  # the app then has a link to that page
                return 200, kind, body
            return 404, "application/json", _error("There is no such address.")

        def _api(self, path: str, query: dict[str, str]) -> tuple[int, str, bytes]:
            try:
                body = shown.answer(self.command, path, query)
            except NotThere:
                return 404, "application/json", _error("There is no such record in this directory.")
            except ContractError as exc:
                return 400, "application/json", _error(str(exc))
            return 200, "application/json", json.dumps(body, allow_nan=False).encode()

        def _send(self, status: int, kind: str, body: bytes) -> None:
            try:
                self._write(status, kind, body)
            except ConnectionError:
                pass  # the browser went to another page before it had everything

        def _write(self, status: int, kind: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8" if kind.startswith("text/") else kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", _POLICY)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _handle

        def log_message(self, *_: Any) -> None:
            pass

    return _Server(("127.0.0.1", port), Handler)


def _error(message: str) -> bytes:
    return json.dumps({"error": {"message": message}}).encode()


def newest_page(directory: str | os.PathLike[str]) -> str:
    """The address of the demo or of the newest report, so that whoever opens it lands there. Empty: the
    start page."""
    if (Path(directory) / DOCUMENT).is_file():
        return "demo"
    page = Shown(directory).answer("GET", "/v1/assessments", {"limit": "200"})
    found = [Assessment.from_dict(item) for item in page["records"] if not _unreadable(item)]
    return f"results/{found[0].assessment_id}" if found else ""


def newest_text(directory: str | os.PathLike[str]) -> str:
    """What the page at `newest_page` says first, and what its certificate is worth now."""
    page = Shown(directory).answer("GET", "/v1/assessments", {"limit": "200"})
    found = [Assessment.from_dict(item) for item in page["records"] if not _unreadable(item)]
    done = load(directory, found[0].assessment_id) if found else None
    return "" if done is None else f"{done.assessment.verdict}: {title(done)}\n{given(done)}\n"


def built(web: Path = WEB) -> bool:
    return (web / "index.html").is_file()
