"""The HTTP API of the service. docs/architecture.md, section 10, lists the resources.

- The organization and the project of a request come from its key, and from nothing that the request
  says. A record that names another project is refused, and a record of another project is not found.
- Every error has one shape: `{"error": {"code": ..., "message": ...}}`.
- Nothing of a body, a key or a stored record is logged: a failure is logged by its kind and place.
  `observe.py` has the log, the spans and the metrics.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from enum import StrEnum
from functools import partial
from typing import Annotated, Any, TypeVar

from fastapi import Body, Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from plotarmor.contract import ContractError
from plotarmor.interfaces import Conflict
from plotarmor.schema import (
    AcceptedJob,
    ActionReceipt,
    ActionRecord,
    ActionState,
    AgentVersion,
    Assessment,
    Attempt,
    ClaimReceipt,
    ConfirmedBy,
    Event,
    ExternalAction,
    Passport,
    Payload,
    PayloadState,
    Record,
    Settlement,
    UnverifiedCertificate,
    Window,
)
from plotarmor.service import certificates as certificate_service
from plotarmor.service import observe, runs
from plotarmor.storage import (
    Database,
    PostgresActionStore,
    PostgresEventStore,
    PostgresRecordStore,
    Principal,
    StorageError,
    find_key,
    revoke_key,
)

logger = logging.getLogger("plotarmor.service")

MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_EVENTS = 1_000  # in one request
MOST = 200  # records on one page
# All that a person may say with a settlement. Whatever joins the request later is refused until it is here.
SETTLES = {"record", "state", "now_ms", "effect_id", "confirmed_by", "settlement"}
NOT_FOUND = "There is no such record in this project."
T = TypeVar("T")


class Refused(Exception):
    """A request that gets an error answer."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _error(status: int, code: str, message: str, **more: Any) -> JSONResponse:
    observe.refused(code)
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse({"error": {"code": code, "message": message, **more}}, status, headers)


# --- Who asks ---


def key_of(request: Request, authorization: Annotated[str | None, Header()] = None) -> Principal:
    kind, _, key = (authorization or "").partition(" ")
    database: Database = request.app.state.database
    who = find_key(database, key.strip()) if kind.lower() == "bearer" and key.strip() else None
    if who is None:
        # The same answer for no key, a wrong one and one that was revoked.
        raise Refused(401, "no_key", "The service needs a key: send `Authorization: Bearer <key>`.")
    observe.asked_by(who)
    return who


def need(who: Principal, *scopes: str) -> None:
    """Refuse a key that has none of these scopes."""
    if not who.scopes.intersection(scopes):
        raise Refused(403, "not_permitted", f"This key lacks the scope `{'` or `'.join(scopes)}`.")


def may(*scopes: str) -> Callable[[Principal], Principal]:
    def check(who: Annotated[Principal, Depends(key_of)]) -> Principal:
        need(who, *scopes)
        return who

    return check


Anyone = Annotated[Principal, Depends(key_of)]
Ingest = Annotated[Principal, Depends(may("ingest"))]
Read = Annotated[Principal, Depends(may("read"))]
IngestOrSettle = Annotated[Principal, Depends(may("ingest", "settle"))]
Assess = Annotated[Principal, Depends(may("assess"))]
Admin = Annotated[Principal, Depends(may("admin"))]
Json = Annotated[dict[str, Any], Body()]


# --- Reading a request ---


def read(body: dict[str, Any], names: Mapping[str, type]) -> list[Any]:
    """The fields of a body. A name with `?` may be missing or null. An unknown one is refused."""
    unknown = sorted(set(body) - {name.rstrip("?") for name in names})
    if unknown:
        raise ContractError(unknown[0], "is not a field of this request")
    out = []
    for name, kind in names.items():
        value = body.get(name.rstrip("?"))
        if value is None:
            if not name.endswith("?"):
                raise ContractError(name, "is missing")
        elif issubclass(kind, Record):
            value = kind.from_dict(value)
        elif issubclass(kind, StrEnum):
            if value not in [item.value for item in kind]:
                raise ContractError(name, f"must be one of {', '.join(kind)}")
            value = kind(value)
        elif kind is int and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise ContractError(name, "must be a whole number, 0 or more")
        elif not isinstance(value, kind):
            raise ContractError(name, f"must be a {kind.__name__}")
        out.append(value)
    return out


def _reason(body: Mapping[str, Any], default: str | None = None) -> str:
    reason = body.get("reason", default)
    if not isinstance(reason, str) or not reason.strip():
        raise ContractError("reason", "is required")
    return reason

def own(who: Principal, record: Any) -> None:
    if (record.org_id, record.project_id) != (who.org_id, who.project_id):
        raise Refused(
            403,
            "wrong_project",
            "This key is for another organization or project than the one that the record names. "
            f"Use organization {who.org_id!r} and project {who.project_id!r}.",
        )


def _without_answers(record: ActionRecord) -> ActionRecord:
    job = record.job
    if job is not None:
        job = replace(job, answer=Payload(PayloadState.REDACTED, {}, ("answer",)))
    return replace(record, result=None, job=job)


def page_of(limit: int, cursor: str | None) -> tuple[int, str | None]:
    if limit < 1:
        raise ContractError("limit", "must be at least 1")
    return min(limit, MOST), cursor


class _Outside:
    """Around the whole app: what must hold for every request, whatever the app does with it.

    - A body of more than `most` bytes is refused: at once if the request says so, and else as soon as
      that much has arrived. So no request makes the service hold more than that.
    - A failure that nothing else handles is answered here and logged by its kind. It does not go on to
      the server, which would log its message, and that can hold what was sent.
    """

    def __init__(self, app: ASGIApp, most: int) -> None:
        self.app, self.most = app, most

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        too_large = Refused(413, "too_large", f"The request is larger than {self.most} bytes. Send less at once.")
        said = dict(scope["headers"]).get(b"content-length", b"0")
        if not said.isdigit() or int(said) > self.most:
            await _error(too_large.status, too_large.code, too_large.message)(scope, receive, send)
            return
        messages: list[Message] = []
        body = bytearray()
        while True:
            message = await receive()
            messages.append(message)
            body.extend(message.get("body", b""))
            if len(body) > self.most:
                await _error(too_large.status, too_large.code, too_large.message)(scope, receive, send)
                return
            if not message.get("more_body", False):
                break
        if scope["method"] == "POST":
            content_type = dict(scope["headers"]).get(b"content-type", b"").split(b";", 1)[0].strip()
            if content_type == b"application/json" or content_type.startswith(b"application/") and content_type.endswith(b"+json"):
                from plotarmor.contract import loads

                try:
                    loads(bytes(body))
                except ContractError as exc:
                    await _error(400, "invalid", str(exc), path=exc.path, problem=exc.message)(scope, receive, send)
                    return
        position = 0

        async def replay() -> Message:
            nonlocal position
            message = messages[position]
            position += 1
            return message

        answered = False

        async def sending(message: Message) -> None:
            nonlocal answered
            answered = True
            await send(message)

        try:
            await self.app(scope, replay, sending)
        except Refused as exc:
            if not answered:
                answered = True
                await _error(exc.status, exc.code, exc.message)(scope, receive, send)
        except ContractError as exc:
            if not answered:
                answered = True
                await _error(400, "invalid", str(exc), path=exc.path, problem=exc.message)(scope, receive, send)
        except Exception as exc:  # noqa: BLE001 - see above
            route = observe.route_of(scope)
            logger.error("%s %s failed with %s", scope["method"], route, observe.place_of(exc))
            if not answered:
                failed = _error(500, "failed", "The service failed. Its log has the kind of the failure.")
                await failed(scope, receive, send)


def create_app(
    database: Database, *, max_body_bytes: int = MAX_BODY_BYTES, telemetry: observe.Telemetry | None = None
) -> FastAPI:
    """The API over one database. The caller has migrated it, and closes it and the telemetry."""
    telemetry = telemetry or observe.Telemetry()
    telemetry.watch(database)
    database.around = partial(observe.span, "database transaction")
    actions = PostgresActionStore(database)
    events = PostgresEventStore(database)
    records = PostgresRecordStore(database)
    # No pages that describe the API: they would be served to anyone, without a key.
    # FastAPI's own telemetry would tell the address and the query, which hold ids and names.
    app = FastAPI(
        title="PlotArmor",
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        telemetry={"tracing": False, "logs": False, "metrics": False},
    )
    app.state.database = database
    app.add_middleware(_Outside, most=max_body_bytes)
    app.add_middleware(observe.Observed, telemetry=telemetry)  # the last one is the outermost

    # --- Errors ---

    @app.exception_handler(Refused)
    def refused(_: Request, exc: Refused) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message)

    @app.exception_handler(ContractError)
    def invalid(_: Request, exc: ContractError) -> JSONResponse:
        return _error(400, "invalid", str(exc), path=exc.path, problem=exc.message)

    @app.exception_handler(Conflict)
    def conflict(_: Request, exc: Conflict) -> JSONResponse:
        return _error(409, "conflict", str(exc))

    @app.exception_handler(RequestValidationError)
    def unreadable(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Where the problem is, and not the value that was sent.
        where = ", ".join(sorted({".".join(str(part) for part in error["loc"]) for error in exc.errors()}))
        return _error(400, "invalid", f"The request cannot be read: {where}.")

    @app.exception_handler(StorageError)
    def store_failed(request: Request, exc: StorageError) -> JSONResponse:
        observe.count("plotarmor.database.failures")
        logger.error("%s %s: the database failed: %s", request.method, observe.route_of(request.scope), exc)
        return _error(503, "store_failed", "The service cannot reach its database. Try again later.")

    @app.exception_handler(HTTPException)
    def by_status(_: Request, exc: HTTPException) -> JSONResponse:
        known = {
            404: ("not_found", "There is no such address."),
            405: ("not_allowed", "This address does not take this method."),
        }
        code, message = known.get(exc.status_code, ("refused", "The service refused the request."))
        return _error(exc.status_code, code, message)

    # --- The key ---

    @app.get("/v1/key")
    def whose_key(who: Anyone) -> dict[str, Any]:
        return {
            "org_id": who.org_id,
            "project_id": who.project_id,
            "key_id": who.key_id,
            "label": who.label,
            "scopes": sorted(who.scopes),
        }

    # --- Assessments and certificates ---

    @app.post("/v1/assessments")
    def store_assessment(body: Json, who: Assess) -> dict[str, Any]:
        assessment, stored, keys = certificate_service.assessment_bundle(body, who.org_id, who.project_id)
        if keys is not None:
            need(who, "admin")
        records.put_all(who.org_id, who.project_id, stored)
        if keys is not None:
            from plotarmor.storage import store_keys

            store_keys(
                database,
                who.org_id,
                who.project_id,
                keys,
                actor_key_id=who.key_id,
                actor_label=who.label,
                reason=_reason(body, "stored"),
            )
        return assessment.to_dict()

    @app.get("/v1/assessments")
    def assessments(who: Read, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
        page = records.list(who.org_id, who.project_id, Assessment, cursor=cursor, limit=limit)
        return {"records": [record.to_dict() for record in page.records], "next_cursor": page.next_cursor}

    @app.get("/v1/assessments/{assessment_id}")
    def assessment(assessment_id: str, who: Read) -> dict[str, Any]:
        found = records.get(who.org_id, who.project_id, Assessment, assessment_id)
        if found is None:
            raise Refused(404, "not_found", NOT_FOUND)
        return found.to_dict()

    @app.get("/v1/assessments/{assessment_id}/report")
    def assessment_report(assessment_id: str, who: Read) -> dict[str, Any]:
        found = records.get(who.org_id, who.project_id, Assessment, assessment_id)
        if found is None:
            raise Refused(404, "not_found", NOT_FOUND)
        return certificate_service.report_of(database, events, records, found)

    @app.get("/v1/assessments/{assessment_id}/{part}")
    def assessment_part(assessment_id: str, part: str, who: Read) -> dict[str, Any]:
        found = records.get(who.org_id, who.project_id, Assessment, assessment_id)
        if found is None:
            raise Refused(404, "not_found", NOT_FOUND)
        if part not in {"toolcert", "chaosbench", "stability", "receipts", "economics"}:
            raise Refused(404, "not_found", NOT_FOUND)
        part_record = certificate_service.assessment_part(records, found, part)
        if part_record is None:
            raise Refused(404, "not_found", NOT_FOUND)
        return part_record.to_dict()

    @app.post("/v1/certificates")
    def store_certificate(body: Json, who: Assess) -> dict[str, Any]:
        raw = body.get("certificate", body)
        signed = UnverifiedCertificate.from_dict(raw)
        about = signed.read_unverified().assessment
        if (about.org_id, about.project_id) != (who.org_id, who.project_id):
            raise Refused(403, "wrong_project", "This certificate belongs to another organization or project.")
        if body.get("keys") is not None:
            need(who, "admin")
        records.put_all_audited(
            who.org_id,
            who.project_id,
            [signed],
            actor_key_id=who.key_id,
            actor_label=who.label,
            action="certificate.issued",
            reason=_reason(body, "stored"),
            subject_kind="certificate",
            subject_id=signed.certificate_id,
        )
        if body.get("keys") is not None:
            from plotarmor.storage import store_keys

            store_keys(
                database,
                who.org_id,
                who.project_id,
                certificate_service.certificate.KeyList.from_dict(body["keys"]),
                actor_key_id=who.key_id,
                actor_label=who.label,
                reason=_reason(body, "stored"),
            )
        return signed.to_dict()

    @app.get("/v1/certificates")
    def certificates(who: Read, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
        page = records.list(who.org_id, who.project_id, UnverifiedCertificate, cursor=cursor, limit=limit)
        return {"records": [record.to_dict() for record in page.records], "next_cursor": page.next_cursor}

    @app.get("/v1/certificates/{certificate_id}")
    def certificate_record(certificate_id: str, who: Read) -> dict[str, Any]:
        found = records.get(who.org_id, who.project_id, UnverifiedCertificate, certificate_id)
        if found is None:
            raise Refused(404, "not_found", NOT_FOUND)
        return found.to_dict()

    @app.post("/v1/certificates/{certificate_id}:verify")
    def verify_certificate(certificate_id: str, who: Read) -> dict[str, Any]:
        found = records.get(who.org_id, who.project_id, UnverifiedCertificate, certificate_id)
        if found is None:
            raise Refused(404, "not_found", NOT_FOUND)
        return certificate_service.verify_certificate(database, events, records, found, who.org_id, who.project_id).to_dict()

    @app.post("/v1/certificates/{certificate_id}:revoke")
    def revoke_certificate(certificate_id: str, body: Json, who: Admin) -> dict[str, Any]:
        reason = body.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ContractError("reason", "is required")
        found = certificate_service.revoke_certificate(
            records,
            who.org_id,
            who.project_id,
            certificate_id,
            actor_key_id=who.key_id,
            actor_label=who.label,
            reason=reason,
        )
        if found is None:
            records.audit_only(
                who.org_id,
                who.project_id,
                actor_key_id=who.key_id,
                actor_label=who.label,
                action="certificate.revoked",
                subject_kind="certificate",
                subject_id=certificate_id,
                reason=reason,
            )
            raise Refused(404, "not_found", NOT_FOUND)
        return found.to_dict()

    @app.get("/v1/drift-reports")
    def drift_reports(
        who: Read,
        limit: int = 50,
        cursor: str | None = None,
        certificate_id: str | None = None,
    ) -> dict[str, Any]:
        where = {} if certificate_id is None else {"certificate_id": certificate_id}
        page = records.list(who.org_id, who.project_id, certificate_service.DriftReport, where=where, cursor=cursor, limit=limit)
        return {"records": [record.to_dict() for record in page.records], "next_cursor": page.next_cursor}

    @app.post("/v1/drift-reports")
    def compare_drift(body: Json, who: Assess) -> dict[str, Any]:
        certificate_id, window_data, run_ids, running_data = certificate_service.read_drift_request(body)
        window = Window.from_dict(window_data)
        running = None if running_data is None else AgentVersion.from_dict(running_data)
        ids = tuple(run_ids)
        if not ids:
            raise ContractError("run_ids", "must name at least one stored production run")
        if running is None:
            observed = certificate_service.observed_runs(events, records, who.org_id, who.project_id, ids)
            running = observed[0].start.context.agent
        found = certificate_service.compare_stored(
            database,
            events,
            records,
            who.org_id,
            who.project_id,
            certificate_id,
            running,
            window,
            ids,
        )
        if found is None:
            raise Refused(404, "not_found", NOT_FOUND)
        return found.to_dict()

    @app.post("/v1/key:revoke")
    def revoke_api_key(body: Json, who: Admin) -> dict[str, Any]:
        key_id, reason = read(body, {"key_id": str, "reason": str})
        if not reason.strip():
            raise ContractError("reason", "is required")
        if key_id == who.key_id:
            raise Refused(409, "self_revocation", "Use another admin key to revoke this key.")
        revoked = revoke_key(
            database,
            who.org_id,
            who.project_id,
            key_id,
            actor_key_id=who.key_id,
            actor_label=who.label,
            reason=reason,
        )
        if not revoked:
            raise Refused(404, "not_found", NOT_FOUND)
        return {"revoked": True}

    @app.post("/v1/keys/{key_id}:revoke")
    def revoke_api_key_at(key_id: str, body: Json, who: Admin) -> dict[str, Any]:
        reason, = read(body, {"reason": str})
        if not reason.strip():
            raise ContractError("reason", "is required")
        if key_id == who.key_id:
            raise Refused(409, "self_revocation", "Use another admin key to revoke this key.")
        revoked = revoke_key(
            database,
            who.org_id,
            who.project_id,
            key_id,
            actor_key_id=who.key_id,
            actor_label=who.label,
            reason=reason,
        )
        if not revoked:
            raise Refused(404, "not_found", NOT_FOUND)
        return {"revoked": True}


    @app.get("/v1/actions:now")
    def now(who: Ingest) -> dict[str, int]:
        return {"now_ms": actions.now_ms()}

    @app.post("/v1/actions:claim")
    def claim(body: Json, who: Ingest) -> dict[str, Any]:
        action, attempt, now_ms = read(body, {"action": ExternalAction, "attempt": Attempt, "now_ms": int})
        own(who, action)
        claimed = actions.claim(action, attempt, now_ms)
        observe.count("plotarmor.claims", outcome=claimed.outcome.value)
        return claimed.to_dict()

    @app.post("/v1/actions:retry")
    def retry(body: Json, who: Ingest) -> dict[str, Any]:
        record, attempt, now_ms = read(body, {"record": ActionRecord, "attempt": Attempt, "now_ms": int})
        own(who, record)
        try:
            again = actions.retry(record, attempt, now_ms)
        except ContractError:
            raise
        except ValueError as exc:
            raise Refused(409, "ended", str(exc)) from exc
        return {"record": None if again is None else again.to_dict()}

    @app.post("/v1/actions:finish")
    def finish(body: Json, who: IngestOrSettle) -> dict[str, Any]:
        record, state, now_ms, settles_at_ms, effect_id, extra, result, by, settlement, job = read(
            body,
            {
                "record": ActionRecord,
                "state": ActionState,
                "now_ms": int,
                "settles_at_ms?": int,
                "effect_id?": str,
                "extra_effect_ids?": list,
                "result?": Payload,
                "confirmed_by?": ConfirmedBy,
                "settlement?": Settlement,
                "job?": AcceptedJob,
            },
        )
        # The key of an agent ends its own writes. It does not speak for a person, and the key of a person
        # does not speak for a tool.
        by_person = settlement is not None or by is ConfirmedBy.PERSON
        need(who, "settle" if by_person else "ingest")
        if by_person:
            for name in sorted(set(body) - SETTLES):
                if body[name] is not None:
                    raise ContractError(name, "is not for a person to say. Only the tool can")
        if settlement is not None and settlement.person != who.label:
            raise Refused(403, "wrong_person", f"This key decides in the name of {who.label!r}, and of nobody else.")
        own(who, record)
        try:
            finished = actions.finish(
                record,
                state,
                now_ms,
                settles_at_ms=settles_at_ms,
                effect_id=effect_id,
                extra_effect_ids=tuple(extra or ()),
                result=result,
                confirmed_by=by,
                settlement=settlement,
                job=job,
                audit_actor=(who.key_id, who.label) if by_person else None,
            )
        except ContractError:
            raise
        except ValueError as exc:  # the write has ended, or a person looked too early
            raise Refused(409, "ended", str(exc)) from exc
        if finished:
            observe.count("plotarmor.writes.ended", state=state.value, by=by.value if by else "nobody")
        return {"finished": finished}

    @app.post("/v1/actions:find")
    def find(body: Json, who: IngestOrSettle) -> dict[str, Any]:
        (action_key,) = read(body, {"action_key": str})
        found = actions.find(who.org_id, who.project_id, action_key)
        if "ingest" not in who.scopes:  # the stored result is for the agent that repeats the write
            found = [_without_answers(record) for record in found]
        return {"records": [record.to_dict() for record in found]}

    # --- Runs ---

    @app.post("/v1/runs/{run_id:path}/events")
    def add_events(run_id: str, body: Json, who: Ingest) -> dict[str, Any]:
        given, complete = read(body, {"events": list, "complete?": bool})
        if len(given) > MAX_EVENTS:
            raise Refused(413, "too_large", f"Send at most {MAX_EVENTS} events at once.")
        batch = [Event.from_dict(item) for item in given]
        for event in batch:
            own(who, event)
        stored = events.add(who.org_id, who.project_id, run_id, batch, complete=complete)
        observe.count("plotarmor.events.stored", stored)
        runs.opened(records, batch)
        return {"stored": stored}

    @app.get("/v1/runs/{run_id:path}/events")
    def list_events(run_id: str, who: Read, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
        limit, cursor = page_of(limit, cursor)
        after = runs.seq_of(cursor)
        found = events.read(who.org_id, who.project_id, run_id, after, limit + 1)
        if not found and after == 0:
            raise Refused(404, "not_found", NOT_FOUND)
        more = len(found) > limit
        return {
            "records": [event.to_dict() for event in found[:limit]],
            "next_cursor": runs.cursor_of(found[limit - 1].seq) if more else None,
        }

    @app.get("/v1/runs/{run_id:path}/passport")
    def passport(run_id: str, who: Read) -> dict[str, Any]:
        found = runs.settle(database, events, records, who.org_id, who.project_id, run_id)
        if found is None:
            raise Refused(404, "not_found", NOT_FOUND)
        return found.to_dict()

    @app.get("/v1/runs/{run_id:path}/result")
    def result(run_id: str, who: Read) -> dict[str, Any]:
        found = runs.settle(database, events, records, who.org_id, who.project_id, run_id)
        judged = None if found is None else runs.result_of(records, who.org_id, who.project_id, run_id, found)
        if judged is None:
            raise Refused(404, "not_found", NOT_FOUND)
        return judged.to_dict()

    def listed(kind: Any, who: Principal, request: Request, limit: int, cursor: str | None) -> dict[str, Any]:
        """A page of records, newest first. Every other parameter is a field and the value it must have."""
        limit, cursor = page_of(limit, cursor)
        if kind is Passport:
            runs.settle_open(database, events, records, who.org_id, who.project_id, cursor)
        where = {name: value for name, value in request.query_params.items() if name not in ("limit", "cursor")}
        page = records.list(who.org_id, who.project_id, kind, where=where, cursor=cursor, limit=limit)
        return {"records": [record.to_dict() for record in page.records], "next_cursor": page.next_cursor}

    @app.get("/v1/runs/{run_id:path}/receipts")
    def receipts(
        run_id: str, who: Read, request: Request, limit: int = 50, cursor: str | None = None
    ) -> dict[str, Any]:
        limit, cursor = page_of(limit, cursor)
        page = records.list(
            who.org_id, who.project_id, ClaimReceipt, where={"run_id": run_id}, cursor=cursor, limit=limit
        )
        return {"records": [record.to_dict() for record in page.records], "next_cursor": page.next_cursor}

    @app.get("/v1/passports")
    def passports(who: Read, request: Request, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
        return listed(Passport, who, request, limit, cursor)

    @app.get("/v1/action-receipts")
    def action_receipts(who: Read, request: Request, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
        return listed(ActionReceipt, who, request, limit, cursor)

    @app.get("/healthz")
    def health() -> dict[str, str]:
        """Whether the service and its database answer. It needs no key, and says nothing else."""
        with database.anyone() as cursor:
            cursor.execute("SELECT 1")
        return {"status": "ok"}

    return app
