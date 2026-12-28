from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import secrets
from typing import Any
from uuid import uuid4

from plotarmor.contract import ContractError
from plotarmor.interfaces import Conflict
from plotarmor.schema import (
    ActionRecord,
    ActionState,
    Attempt,
    ConfirmedBy,
    Event,
    ExternalAction,
    Passport,
    Payload,
)
from plotarmor.storage import Database, PostgresActionStore, PostgresEventStore, PostgresRecordStore


SCOPES = frozenset({"ingest", "read", "assess", "admin"})
MAX_BODY_BYTES = 1024 * 1024
MAX_PAGE_SIZE = 200
MAX_EVENT_BATCH = 1000


@dataclass(frozen=True, slots=True)
class Principal:
    org_id: str
    project_id: str
    key_id: str
    scopes: frozenset[str]


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, path: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.path = path


def _token_hash(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def create_api_key(
    database: Database,
    org_id: str,
    project_id: str,
    scopes: set[str] | frozenset[str],
    *,
    key_id: str | None = None,
    expires_at_ms: int | None = None,
) -> str:
    """Create a synthetic API key and return the raw value once."""
    invalid = set(scopes) - SCOPES
    if not scopes or invalid:
        raise ValueError(f"unknown or empty scopes: {', '.join(sorted(invalid))}")
    key_id = key_id or secrets.token_hex(8)
    token = f"pa_live_{key_id}.{secrets.token_urlsafe(32)}"
    with database.transaction(org_id, project_id) as cursor:
        cursor.execute(
            "INSERT INTO plotarmor.api_keys "
            "(org_id, project_id, key_id, key_hash, display_prefix, scopes, expires_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, CASE WHEN %s IS NULL THEN NULL ELSE to_timestamp(%s / 1000.0) END)",
            (
                org_id,
                project_id,
                key_id,
                _token_hash(token),
                token[:16],
                list(sorted(scopes)),
                expires_at_ms,
                expires_at_ms,
            ),
        )
    return token


def _auth(database: Database, token: str) -> Principal:
    token_hash = _token_hash(token)
    with database.transaction(api_key_hash=token_hash) as cursor:
        cursor.execute(
            "SELECT org_id, project_id, key_id, scopes FROM plotarmor.api_keys "
            "WHERE key_hash = %s AND revoked_at IS NULL "
            "AND (expires_at IS NULL OR expires_at > clock_timestamp())",
            (token_hash,),
        )
        row = cursor.fetchone()
    if row is None:
        raise ApiError(401, "unauthorized", "The API key is not valid")
    return Principal(row[0], row[1], row[2], frozenset(row[3]))


def _bearer(value: str | None) -> str:
    if value is None or not value.startswith("Bearer "):
        raise ApiError(401, "unauthorized", "Send a bearer API key")
    token = value[7:].strip()
    if not token or len(token) > 512 or any(char.isspace() for char in token):
        raise ApiError(401, "unauthorized", "The API key is not valid")
    return token


def _event(raw: Any, principal: Principal, run_id: str) -> Event:
    event = Event.from_dict(raw)
    if (event.org_id, event.project_id, event.run_id) != (
        principal.org_id,
        principal.project_id,
        run_id,
    ):
        raise ApiError(404, "not_found", "The run does not exist")
    return event


def _scoped_action(raw: Any, principal: Principal) -> ExternalAction:
    action = ExternalAction.from_dict(raw)
    if (action.org_id, action.project_id) != (principal.org_id, principal.project_id):
        raise ApiError(404, "not_found", "The action does not exist")
    return action


def _payload_events(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("events"), list):
        return payload["events"]
    raise ContractError("events", "must be a list or an object with an events list")


def _body_pair(payload: Any, first: str, second: str) -> tuple[Any, Any]:
    if not isinstance(payload, dict):
        raise ContractError("body", "must be an object")
    if first not in payload or second not in payload:
        raise ContractError("body", f"needs {first!r} and {second!r}")
    return payload[first], payload[second]


def create_app(
    dsn: str | None = None,
    *,
    database: Database | None = None,
    event_store: PostgresEventStore | None = None,
    action_store: PostgresActionStore | None = None,
    record_store: PostgresRecordStore | None = None,
    migrate: bool = False,
) -> Any:
    """Build the versioned FastAPI service without taking tenant scope from request bodies."""
    try:
        from fastapi import Depends, FastAPI, Request
        from fastapi.exceptions import RequestValidationError
        from fastapi.responses import JSONResponse
    except ImportError as exc:
        raise RuntimeError("The service extra is required for create_app") from exc

    if database is None:
        if not dsn:
            raise ValueError("dsn or database is required")
        database = Database(dsn)
    event_store = event_store or PostgresEventStore(database)
    action_store = action_store or PostgresActionStore(database)
    record_store = record_store or PostgresRecordStore(database)

    app = FastAPI(title="PlotArmor", docs_url=None, redoc_url=None)
    if migrate:
        from plotarmor.storage.migrations import MigrationRunner

        MigrationRunner(database).apply()

    @app.middleware("http")
    async def request_boundary(request: Request, call_next: Any) -> Any:
        request_id = request.headers.get("X-Request-ID", "").strip()
        if not request_id or len(request_id) > 128 or any(char.isspace() for char in request_id):
            request_id = str(uuid4())
        request.state.request_id = request_id
        length = request.headers.get("Content-Length")
        if length is not None:
            try:
                too_large = int(length) > MAX_BODY_BYTES or int(length) < 0
            except ValueError:
                too_large = True
            if too_large:
                response = _error_response(413, "body_too_large", "The request body is too large")
                response.headers["X-Request-ID"] = request_id
                return response
        try:
            response = await call_next(request)
        except ApiError as exc:
            response = _error_response(exc.status, exc.code, exc.message, exc.path)
        response.headers["X-Request-ID"] = request_id
        return response

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError) -> Any:
        return _error_response(exc.status, exc.code, exc.message, exc.path)

    @app.exception_handler(ContractError)
    async def contract_error(_: Request, exc: ContractError) -> Any:
        return _error_response(400, "invalid_record", exc.message, exc.path)

    @app.exception_handler(Conflict)
    async def conflict_error(_: Request, exc: Conflict) -> Any:
        return _error_response(409, "conflict", str(exc))

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> Any:
        errors = exc.errors()
        path = ".".join(str(item) for item in errors[0].get("loc", ())) if errors else None
        return _error_response(400, "invalid_request", "The request is not valid", path)

    async def principal(request: Request) -> Principal:
        return _auth(database, _bearer(request.headers.get("Authorization")))

    def requires(scope: str) -> Any:
        async def dependency(item: Principal = Depends(principal)) -> Principal:
            if scope not in item.scopes and "admin" not in item.scopes:
                raise ApiError(403, "forbidden", f"The API key needs the {scope} scope")
            return item

        return dependency

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def ready() -> dict[str, str]:
        try:
            with database.raw_transaction() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except Exception as exc:
            raise ApiError(503, "not_ready", "The database is not ready") from exc
        return {"status": "ready"}

    @app.post("/v1/runs/{run_id}/events")
    async def append_events(run_id: str, payload: Any, item: Principal = Depends(requires("ingest"))) -> dict[str, int]:
        raw_events = _payload_events(payload)
        if not 1 <= len(raw_events) <= MAX_EVENT_BATCH:
            raise ApiError(413, "batch_too_large", f"An event batch must contain 1 to {MAX_EVENT_BATCH} events")
        events = tuple(_event(raw, item, run_id) for raw in raw_events)
        count = event_store.append_batch(events)
        return {"accepted": count, "total": len(events)}

    @app.get("/v1/runs/{run_id}/events")
    async def read_events(run_id: str, after_seq: int = 0, item: Principal = Depends(requires("read"))) -> dict[str, Any]:
        events = event_store.read(item.org_id, item.project_id, run_id, after_seq)
        return {"events": [event.to_dict() for event in events]}

    @app.get("/v1/runs/{run_id}/passport")
    async def read_passport(run_id: str, item: Principal = Depends(requires("read"))) -> dict[str, Any]:
        passport = record_store.get(item.org_id, item.project_id, Passport, run_id)
        if passport is None:
            raise ApiError(404, "not_found", "The passport does not exist")
        return passport.to_dict()

    @app.get("/v1/passports")
    async def list_passports(
        cursor: str | None = None,
        limit: int = 50,
        item: Principal = Depends(requires("read")),
    ) -> dict[str, Any]:
        page = record_store.list(item.org_id, item.project_id, Passport, cursor=cursor, limit=limit)
        return {"records": [record.to_dict() for record in page.records], "next_cursor": page.next_cursor}

    @app.post("/v1/actions:claim")
    async def claim_action(payload: Any, item: Principal = Depends(requires("ingest"))) -> dict[str, Any]:
        action_raw, attempt_raw = _body_pair(payload, "action", "attempt")
        action = _scoped_action(action_raw, item)
        attempt = Attempt.from_dict(attempt_raw)
        return action_store.claim(action, attempt).to_dict()

    @app.post("/v1/actions:retry")
    async def retry_action(payload: Any, item: Principal = Depends(requires("ingest"))) -> dict[str, Any]:
        record_raw, attempt_raw = _body_pair(payload, "record", "attempt")
        record = ActionRecord.from_dict(record_raw)
        if getattr(record, "org_id", None) != item.org_id:
            raise ApiError(404, "not_found", "The action does not exist")
        result = action_store.retry(record, Attempt.from_dict(attempt_raw))
        return {"record": None if result is None else result.to_dict()}

    @app.post("/v1/actions:finish")
    async def finish_action(payload: Any, item: Principal = Depends(requires("ingest"))) -> dict[str, bool]:
        record_raw, state_raw = _body_pair(payload, "record", "state")
        record = ActionRecord.from_dict(record_raw)
        if getattr(record, "org_id", None) != item.org_id:
            raise ApiError(404, "not_found", "The action does not exist")
        state = ActionState(state_raw)
        return {
            "finished": action_store.finish(
                record,
                state,
                int(payload.get("at_ms", 0)),
                settles_at_ms=payload.get("settles_at_ms"),
                effect_id=payload.get("effect_id"),
                result=None if payload.get("result") is None else Payload.from_dict(payload["result"]),
                confirmed_by=None
                if payload.get("confirmed_by") is None
                else ConfirmedBy(payload["confirmed_by"]),
            )
        }

    @app.delete("/v1/runs/{run_id}")
    async def erase_run(run_id: str, item: Principal = Depends(requires("admin"))) -> dict[str, Any]:
        return {
            "events_erased": event_store.erase_run(item.org_id, item.project_id, run_id),
            "records_erased": record_store.erase_run(item.org_id, item.project_id, run_id),
        }

    return app


def _error_response(status: int, code: str, message: str, path: str | None = None) -> Any:
    try:
        from fastapi.responses import JSONResponse
    except ImportError as exc:
        raise RuntimeError("The service extra is required for create_app") from exc
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "path": path}})
