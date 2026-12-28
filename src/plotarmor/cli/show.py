"""`plotarmor show`: the web app over the records in one directory, on this machine only.

It answers the addresses of docs/architecture.md, section 10, that the web app reads. Records are read
from the files for every request, so what it shows is what is there.
"""

from __future__ import annotations

import json
import mimetypes
import os
import time
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from plotarmor import certificate
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.cli.assess import as_json, load
from plotarmor.cli.records import DirectoryEvents, DirectoryRecords
from plotarmor.contract import ContractError, RunResult, loads
from plotarmor.passport import finalize
from plotarmor.schema import (
    ActionReceipt,
    Assessment,
    ClaimReceipt,
    DriftReport,
    Passport,
    UnverifiedCertificate,
    Verification,
    VerificationState,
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
        keys = Path(directory) / "keys.json"
        self.keys = certificate.KeyList(())
        if keys.exists():
            self.keys = certificate.KeyList.from_dict(loads(keys.read_bytes()))
        self.directory = Path(directory)

    def answer(self, method: str, path: str, query: Mapping[str, str]) -> Any:
        parts = [unquote(part) for part in path.removeprefix("/v1/").split("/")]
        match parts:
            case ["certificates", name] if method == "POST" and name.endswith(":verify"):
                return self._verify(name.removesuffix(":verify"))
            case _ if method != "GET":
                raise NotThere
            case ["runs", run_id, "events"]:
                events = DirectoryEvents(self.directory).read(*SCOPE, run_id, 0)
                if not events:
                    raise NotThere
                return _page([event.to_dict() for event in events], query)
            case ["runs", run_id, "receipts"]:
                mine = [r.to_dict() for r in self.records.all(ClaimReceipt) if r.run_id == run_id]
                return _page(mine, query)
            case ["runs", run_id, part] if part in _ONE:
                return self._one(_ONE[part], run_id)
            case [name] if name in _LISTS:
                found = self.records.list(*SCOPE, _LISTS[name], limit=10**6).records
                held = [self._held(r) if isinstance(r, Assessment) else r for r in found]
                records = [record.to_dict() for record in held]
                wanted = {k: v for k, v in query.items() if k not in ("cursor", "limit")}
                return _page([r for r in records if all(_at(r, k) == v for k, v in wanted.items())], query)
            case ["assessments", assessment_id, "report"]:
                if (done := load(self.directory, assessment_id)) is None:
                    raise NotThere
                return as_json(done)
            case [name, record_id] if name in ("assessments", "certificates"):
                return self._one(_LISTS[name], record_id)
        raise NotThere

    def _one(self, kind: Any, record_id: str) -> Any:
        found = self.records.get(*SCOPE, kind, record_id)
        if found is None and kind is Passport:
            # The test of a tool is no run of the agent, so it is not listed. Its evidence can be opened.
            events = DirectoryEvents(self.directory).read(*SCOPE, record_id, 0)
            found = finalize(events, record_id) if events else None
        if found is None:
            raise NotThere
        return (self._held(found) if isinstance(found, Assessment) else found).to_dict()

    def _held(self, assessment: Assessment) -> Assessment:
        done = load(self.directory, assessment.assessment_id)
        assert done is not None
        return done.assessment

    def _verify(self, certificate_id: str) -> Any:
        signed = self.records.get(*SCOPE, UnverifiedCertificate, certificate_id)
        if signed is None:
            raise NotThere
        now = time.time_ns() // 1_000_000
        about = signed.read_unverified().assessment.assessment_id
        revocations = certificate.revocations_of(self.records, *SCOPE, about, now)
        answer = certificate.verify(signed, self.keys, now, revocations, certificate.Expected(*SCOPE))
        evidence = certificate.StoredEvidence(DirectoryEvents(self.directory), self.records, *SCOPE)
        if answer.usable and (gaps := certificate.unsupported(signed.read_unverified().assessment, evidence)):
            text = f"The signature is good, but the evidence in this directory is not whole: {gaps[0]}"
            return Verification(VerificationState.INVALID, text, now, answer.key_id).to_dict()
        return answer.to_dict()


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


def create_server(directory: str | os.PathLike[str], port: int = 0, web: Path = WEB) -> ThreadingHTTPServer:
    """Bind to this machine only. The caller runs serve_forever() and server_close()."""
    shown = Shown(directory)
    # Looked up here once: a path from outside is never joined to a folder.
    files = {f"/{file.relative_to(web).as_posix()}": file for file in web.rglob("*") if file.is_file()}

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def _handle(self) -> None:
            url = urlsplit(self.path)
            # A page on another site can make its own name lead to this machine.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if not is_loopback(host):
                self._send(403, "application/json", _error("Open this page by its address on this machine."))
            elif url.path.startswith("/v1/"):
                self._send(*self._api(url.path, dict(parse_qsl(url.query))))
            elif self.command == "GET" and "/index.html" in files:
                file = files.get(unquote(url.path), files["/index.html"])  # every other address is a page
                kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                self._send(200, kind, file.read_bytes())
            else:
                self._send(404, "application/json", _error("There is no such address."))

        def _api(self, path: str, query: dict[str, str]) -> tuple[int, str, bytes]:
            try:
                body = shown.answer(self.command, path, query)
            except NotThere:
                return 404, "application/json", _error("There is no such record in this directory.")
            except ContractError as exc:
                return 400, "application/json", _error(str(exc))
            return 200, "application/json", json.dumps(body, allow_nan=False).encode()

        def _send(self, status: int, kind: str, body: bytes) -> None:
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

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def _error(message: str) -> bytes:
    return json.dumps({"error": {"message": message}}).encode()


def built(web: Path = WEB) -> bool:
    return (web / "index.html").is_file()
