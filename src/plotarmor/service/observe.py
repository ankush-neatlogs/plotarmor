"""What the service tells about its own work (OBS-001, OBS-008, OBS-009): a log of one JSON object for each
line, trace spans, and metrics. docs/observability.md lists the names.

- A line and a span name the organization, the project and the key of the request, once its key is known.
  A metric never does: metrics are read by more people, and each value of a label costs memory.
- Nothing that a client sends is told, except a valid `traceparent`: no body, no key, no header, no query
  and no address. An address is told as its route. A run is named by a hash, since people choose its id.
- A failure is told by its kind and its place in the code. Its text can hold what was sent. A line of a
  library is told without the values in it, which can hold the key of the collector.
- Nothing here can fail a request, and without a collector nothing is sent anywhere.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
import time
import traceback
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.context import Context
from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.trace import SpanKind, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from plotarmor.interfaces import Conflict
from plotarmor.storage import Database, Principal

logger = logging.getLogger("plotarmor.service")

NAME = "plotarmor.service"
METHODS = ("GET", "POST")  # every other one is told as OTHER, so that a client cannot make up labels
SECONDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_LABELS = {
    "plotarmor.claims": {"outcome": {"run", "resolve", "wait", "replay", "conflict"}},
    "plotarmor.writes.ended": {
        "state": {"claimed", "uncertain", "accepted", "done", "failed"},
        "by": {"response", "read_back", "person", "job", "total", "nobody"},
    },
    "plotarmor.runs.closed": {"verdict": {"pass", "warn", "block", "not_judged"}},
    "plotarmor.runs.outcomes": {"outcome": {"completed", "failed", "cancelled"}},
    "plotarmor.runs.costs": {"state": {"known", "unknown"}},
    "plotarmor.receipts.checked": {"status": {"met", "not_met", "not_assessed", "inconclusive", "not_applicable"}},
    "plotarmor.shield.decisions": {
        "decision": {
            "run",
            "replay",
            "refuse_conflict",
            "refuse_uncertain",
            "refuse_done",
            "refuse_limit",
            "refuse_not_requested",
            "refuse_tool",
            "requests_unknown",
            "not_needed",
            "unprotected",
            "shield_failed",
        }
    },
    "plotarmor.certificates.failed": {
        "reason": {
            "invalid",
            "unknown_key",
            "not_checked",
            "key_withdrawn",
            "revoked",
            "mismatch",
            "not_yet_valid",
            "expired",
            "revocation_unknown",
            "not_certified",
            "other",
        }
    },
    "plotarmor.drift.results": {"result": {"met", "not_met", "not_assessed", "inconclusive", "not_applicable"}},
}
_PROPAGATOR = TraceContextTextMapPropagator()


class Telemetry:
    """Where spans and metrics go. Without providers they go to those of the process, which do nothing
    unless the program has set them up."""

    def __init__(
        self, tracers: trace.TracerProvider | None = None, meters: metrics.MeterProvider | None = None
    ) -> None:
        self._providers = (tracers, meters)
        self.tracer = trace.get_tracer(NAME, tracer_provider=tracers)
        self._meter = metrics.get_meter(NAME, meter_provider=meters)
        self.duration = self._meter.create_histogram(
            "http.server.request.duration", "s", "Time to answer a request.",
            explicit_bucket_boundaries_advisory=SECONDS,
        )  # fmt: skip
        self._counters = {
            name: self._meter.create_counter(name, unit, text)
            for name, unit, text in (
                ("plotarmor.claims", "{claim}", "Claims of a write, by what the store answered."),
                ("plotarmor.writes.ended", "{write}", "Attempts that ended, by their state."),
                ("plotarmor.events.stored", "{event}", "Events that were new."),
                ("plotarmor.runs.closed", "{run}", "Passports that became final, by verdict."),
                ("plotarmor.runs.outcomes", "{outcome}", "Runs that ended, by outcome."),
                ("plotarmor.runs.costs", "{cost}", "Runs, by whether their cost is known."),
                ("plotarmor.receipts.checked", "{receipt}", "Receipt checks, by status."),
                ("plotarmor.shield.decisions", "{decision}", "Shield decisions, by kind."),
                ("plotarmor.certificates.failed", "{certificate}", "Certificates that failed, by reason."),
                ("plotarmor.drift.results", "{drift}", "Drift checks, by result."),
                ("plotarmor.database.failures", "{failure}", "Requests that the database failed."),
            )
        }

    def count(self, name: str, number: int, **labels: str) -> None:
        allowed = _LABELS.get(name)
        if allowed is not None:
            labels = {
                key: value if value in allowed[key] else "other" for key, value in labels.items() if key in allowed
            }
        self._counters[name].add(number, labels)

    def watch(self, database: Database) -> None:
        """Report the connections of a pool whenever metrics are collected."""

        def connections(_: CallbackOptions) -> Iterable[Observation]:
            now = database.connections()
            return [Observation(now[state], {"state": state}) for state in ("idle", "used")]

        def waiting(_: CallbackOptions) -> Iterable[Observation]:
            return [Observation(database.connections()["waiting"])]

        self._meter.create_observable_gauge("plotarmor.database.connections", [connections], "{connection}")
        self._meter.create_observable_gauge("plotarmor.database.waiting", [waiting], "{request}")

    def close(self, seconds: float = 3.0) -> None:
        """Send what is left, and give up after `seconds`: a collector that does not answer must not keep the
        service from ending. The libraries wait much longer, each for itself."""
        found = [getattr(provider, "shutdown", None) for provider in self._providers]
        threads = [threading.Thread(target=shutdown, daemon=True) for shutdown in found if shutdown is not None]
        until = time.monotonic() + seconds
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(max(0.0, until - time.monotonic()))
        if any(thread.is_alive() for thread in threads):
            logger.warning("the last spans or metrics were not sent: the collector did not answer in time")


def from_environment() -> Telemetry:
    """Send to the collector that the usual variables of OpenTelemetry name, by OTLP over HTTP. Without an
    address, nothing is sent."""

    def wanted(signal: str) -> bool:
        address = os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_ENDPOINT") or os.environ.get(
            "OTEL_EXPORTER_OTLP_ENDPOINT"
        )
        return bool(address) and os.environ.get(f"OTEL_{signal}_EXPORTER", "otlp") != "none"

    if not wanted("TRACES") and not wanted("METRICS"):
        return Telemetry()
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME") or "plotarmor"})
    tracers = meters = None
    if wanted("TRACES"):
        tracers = TracerProvider(resource=resource, shutdown_on_exit=False)
        tracers.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    if wanted("METRICS"):
        reader = PeriodicExportingMetricReader(OTLPMetricExporter())
        meters = MeterProvider(metric_readers=[reader], resource=resource, shutdown_on_exit=False)
    return Telemetry(tracers, meters)


# --- The request that is being answered ---


@dataclass
class _Request:
    """One object for the whole request. The threads that work on it get a copy of the context, and so
    the same object.

    `span` starts when the key is known: before that, the caller has no say in which trace this is. `over`:
    the server can go on in a copy of the context after the end, for example with the next request on the
    connection, which may be of another tenant.
    """

    telemetry: Telemetry
    traced: bool
    request_id: str
    parent: Context
    started_ns: int
    span: trace.Span | None = None
    who: Principal | None = None
    error: str | None = None
    over: bool = False

    def begin(self, parent: Context) -> None:
        if self.traced and self.span is None:
            self.span = self.telemetry.tracer.start_span(
                "request", context=parent, kind=SpanKind.SERVER, start_time=self.started_ns
            )


_now: ContextVar[_Request | None] = ContextVar("plotarmor_request", default=None)


def _request() -> _Request | None:
    request = _now.get()
    return None if request is None or request.over else request


def asked_by(who: Principal) -> None:
    """The key of the request is known."""
    if request := _request():
        request.who = who
        request.begin(request.parent)
        if request.span is not None:
            request.span.set_attributes({f"plotarmor.{name}": value for name, value in _tenant(who).items()})


def refused(code: str) -> None:
    if request := _request():
        request.error = code


def count(name: str, number: int = 1, **labels: str) -> None:
    if request := _request():
        request.telemetry.count(name, number, **labels)


@contextmanager
def span(name: str) -> Iterator[None]:
    """A step of the request. Before its key is known, and outside a request, nothing."""
    request = _request()
    if request is None or request.span is None:
        yield
        return
    with request.telemetry.tracer.start_as_current_span(
        name, context=trace.set_span_in_context(request.span, Context()),
        record_exception=False, set_status_on_exception=False,
    ) as step:  # fmt: skip
        try:
            yield
        except Exception as exc:
            step.set_attribute("error.type", type(exc).__name__)
            if not isinstance(exc, (ValueError, Conflict)):  # those are answers, not failures
                step.set_status(StatusCode.ERROR)
            raise


def route_of(scope: Scope) -> str:
    """The address as the documents have it, without the ids in it."""
    path = getattr(scope.get("route"), "path", None)
    return path.replace("{run_id:path}", "{id}") if isinstance(path, str) else "unknown"


def named(run_id: str) -> dict[str, str]:
    """`extra` for a line about a run."""
    return {"run": hashlib.sha256(run_id.encode("utf-8", "surrogatepass")).hexdigest()[:16]}


def _tenant(who: Principal) -> dict[str, str]:
    return {"org_id": who.org_id, "project_id": who.project_id, "key_id": who.key_id}


class Observed:
    """Around everything else that a request passes: gives it an id, and tells how it ended."""

    def __init__(self, app: ASGIApp, telemetry: Telemetry) -> None:
        self.app, self.telemetry = app, telemetry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope["method"] if scope["method"] in METHODS else "OTHER"
        started, status = time.perf_counter(), 0
        # The spans of the health check would come every few seconds and say nothing.
        traced = scope["path"] != "/healthz"
        request = _Request(self.telemetry, traced, secrets.token_hex(8), _parent(scope), time.time_ns())
        token = _now.set(request)

        async def sending(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = [*message.get("headers", ()), (b"x-request-id", request.request_id.encode())]
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, sending)
            self._tell(scope, method, status, time.perf_counter() - started, request)
        finally:
            if request.span is not None:
                request.span.end()
            request.over = True
            _now.reset(token)

    def _tell(self, scope: Scope, method: str, status: int, seconds: float, request: _Request) -> None:
        route = route_of(scope)
        labels: dict[str, Any] = {
            "http.request.method": method,
            "http.route": route,
            "http.response.status_code": status,
        }
        request.begin(Context())  # without a valid key, a trace of its own
        here = Context() if request.span is None else trace.set_span_in_context(request.span, Context())
        request.telemetry.duration.record(seconds, labels, here)
        if request.span is not None:
            request.span.update_name(f"{method} {route}")
            request.span.set_attributes({**labels, "plotarmor.request_id": request.request_id})
            if request.error is not None:
                request.span.set_attribute("error.type", request.error)
            if status >= 500 or status == 0:
                request.span.set_status(StatusCode.ERROR)
        if route == "/healthz" and status == 200:
            return
        told: dict[str, Any] = {"method": method, "route": route, "status": status, "ms": round(seconds * 1000, 1)}
        if request.error is not None:
            told["error"] = request.error
        logger.info("request", extra=told)


def _parent(scope: Scope) -> Context:
    """The span of the caller, if its header is a valid one. Nothing else of the header is kept. Without it
    the context is empty, and never the current one: that can be left over from another request."""
    given = [value.decode("latin-1") for name, value in scope["headers"] if name == b"traceparent"]
    return _PROPAGATOR.extract({"traceparent": given[0]}, Context()) if len(given) == 1 else Context()


# --- The log ---

FIELDS = ("method", "route", "status", "ms", "error", "run")


class JsonLines(logging.Formatter):
    """One JSON object for each line. A line break in a value cannot start a line of its own."""

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            # Not the values of a library: its text can hold an address or a header with a key in it.
            "message": record.getMessage() if record.name.split(".")[0] == "plotarmor" else str(record.msg),
        }
        for name in FIELDS:
            if (value := getattr(record, name, None)) is not None:
                line[name] = value
        if request := _request():
            line["request_id"] = request.request_id
            line.update(_tenant(request.who) if request.who else {})
            if request.span is not None and (context := request.span.get_span_context()).is_valid:
                line["trace_id"] = trace.format_trace_id(context.trace_id)
        if record.exc_info and record.exc_info[1] is not None:
            line["failure"] = place_of(record.exc_info[1])
        return json.dumps(line)


def place_of(exc: BaseException) -> str:
    """The kind of a failure and where it came up, without its text."""
    frames = traceback.extract_tb(exc.__traceback__)
    kind = type(exc).__name__
    return f"{kind} at {os.path.basename(frames[-1].filename)}:{frames[-1].lineno}" if frames else kind


def log_as_json(level: str) -> None:
    """Every log of this process goes to stderr in one form. Libraries tell only what went wrong."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLines())
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.getLogger("plotarmor").setLevel(level.upper())
