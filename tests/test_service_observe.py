"""What the service tells about its work: the log, the spans and the metrics, and what none of them hold."""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import logging
import os
import re
import signal
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import urlsplit

import psycopg
from opentelemetry import trace
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from plotarmor.client import HttpActionStore
from plotarmor.runtime import Armor
from plotarmor.service import create_app
from plotarmor.service.observe import JsonLines, Telemetry
from plotarmor.storage import StorageError
from tests.action_store import NOW, action, attempt
from tests.passport_cases import ORG, PROJECT, recorded
from tests.runtime_support import MemoryEvents
from tests.service_support import ROOT, ServiceCase, ServiceProcess

SECRET = "sk-synthetic-4242"
CALLER = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"


def setUpModule() -> None:
    """The shell of whoever runs the tests may set telemetry up or switch it off. Each test sets what it needs."""
    rest = {name: value for name, value in os.environ.items() if not name.startswith("OTEL_")}
    unittest.enterModuleContext(mock.patch.dict(os.environ, rest, clear=True))


class ObservedCase(ServiceCase):
    def setUp(self) -> None:
        self.called, self.calling = 0, threading.Lock()
        super().setUp()
        self.spans, self.reader = InMemorySpanExporter(), InMemoryMetricReader()
        self.tracers = TracerProvider()
        self.tracers.add_span_processor(SimpleSpanProcessor(self.spans))
        telemetry = Telemetry(self.tracers, MeterProvider(metric_readers=[self.reader]))
        self.telemetry = telemetry
        self.addCleanup(telemetry.close)
        self.url = self.serve(create_app(self.pool, telemetry=telemetry))
        self.stream = io.StringIO()
        handler = logging.StreamHandler(self.stream)
        handler.setFormatter(JsonLines())
        logger = logging.getLogger("plotarmor")
        before = logger.level, logger.propagate
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        self.addCleanup(setattr, logger, "propagate", before[1])
        self.addCleanup(logger.setLevel, before[0])
        self.addCleanup(logger.removeHandler, handler)

    def requests(self, count: int, trace_id: int | None = None) -> list[ReadableSpan]:
        """The spans of this many requests, all or those of one trace. A span ends after its answer was sent, so
        the test can be there first."""
        until = time.monotonic() + 10
        while True:
            found = [span for span in self.spans.get_finished_spans() if span.kind is trace.SpanKind.SERVER]
            found = [span for span in found if trace_id is None or span.context.trace_id == trace_id]
            if len(found) >= count or time.monotonic() > until:
                return found
            time.sleep(0.01)

    def call(self, method: str, path: str, *rest: Any, **headers: str) -> tuple[int, Any]:
        answer = super().call(method, path, *rest, **headers)
        if path != "/healthz":  # a good health check has no line
            with self.calling:
                self.called += 1
        return answer

    def lines(self, message: str | None = None, requests: int | None = None) -> list[dict[str, Any]]:
        """The log, once it has a line for each request of `call`, or for this many. A line is written after its
        answer was sent, so the test can be there first."""
        until = time.monotonic() + 10
        while True:
            found = [json.loads(line) for line in self.stream.getvalue().splitlines()]
            ended = sum(line["message"] == "request" for line in found)
            if ended >= (self.called if requests is None else requests) or time.monotonic() > until:
                return [line for line in found if message is None or line["message"] == message]
            time.sleep(0.01)

    def points(self) -> dict[str, list[tuple[dict[str, Any], Any]]]:
        """Every metric with its labels and values."""
        data = self.reader.get_metrics_data()
        found: dict[str, list[tuple[dict[str, Any], Any]]] = {}
        for resource in data.resource_metrics if data else ():
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    found[metric.name] = [
                        (dict(point.attributes), getattr(point, "value", getattr(point, "count", None)))
                        for point in metric.data.data_points
                    ]
        return found

    def told(self) -> str:
        """All that the service has told, in one text."""
        spans = "".join(span.to_json() for span in self.spans.get_finished_spans())
        return self.stream.getvalue() + spans + json.dumps(self.points())

    def send(self, name: str) -> str:
        events = recorded(name)
        body = {"events": [event.to_dict() for event in events], "complete": True}
        path = f"/v1/runs/{events[0].run_id}/events"
        self.assertEqual(self.call("POST", path, self.key(ORG, PROJECT), body)[0], 200)
        return events[0].run_id


class LogTest(ObservedCase):
    def test_a_line_names_the_tenant_and_the_route_and_not_the_run(self) -> None:
        run_id = self.send("guarded")
        for org in ("org-1", "org-2"):
            self.call("GET", f"/v1/runs/{run_id}/passport", self.key(org))
        self.call("GET", f"/v1/runs/{run_id}/passport")
        _, ours, theirs, nobody = self.lines("request")
        self.assertEqual(
            {name: ours[name] for name in ("org_id", "project_id", "method", "route", "status", "level")},
            {
                "org_id": "org-1", "project_id": "project-1", "method": "GET",
                "route": "/v1/runs/{id}/passport", "status": 200, "level": "info",
            },
        )  # fmt: skip
        self.assertTrue(ours["key_id"].startswith("key-"))
        self.assertEqual((theirs["org_id"], theirs["status"], theirs["error"]), ("org-2", 404, "not_found"))
        # Without a key nobody is named, and nothing of the last request is left over.
        self.assertEqual((nobody["status"], nobody["error"]), (401, "no_key"))
        self.assertFalse({"org_id", "project_id", "key_id"} & set(nobody))
        self.assertEqual(len({line["request_id"] for line in self.lines()}), 4)
        self.assertNotIn(run_id, self.told())

    def test_the_log_of_two_tenants_at_once_does_not_mix(self) -> None:
        keys = {org: self.key(org) for org in ("org-1", "org-2", "org-3")}

        def ask(org: str) -> None:
            for _ in range(15):
                self.call("GET", f"/v1/runs/{org}/passport", keys[org])

        threads = [threading.Thread(target=ask, args=(org,)) for org in keys]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        by_request = {line["request_id"]: line["org_id"] for line in self.lines("request")}
        self.assertEqual(sorted(by_request.values()), sorted([*keys] * 15))
        for step in self.spans.get_finished_spans():
            if step.parent is None:
                assert step.attributes is not None
                asked = by_request[str(step.attributes["plotarmor.request_id"])]
                self.assertEqual(step.attributes["plotarmor.org_id"], asked)

    def test_a_failure_says_its_kind_and_place_and_not_its_text(self) -> None:
        for failure, status in ((RuntimeError(f"cannot store {SECRET}"), 500), (StorageError("connection lost"), 503)):
            with mock.patch("plotarmor.storage.records.PostgresRecordStore.list", side_effect=failure):
                self.assertEqual(self.call("GET", "/v1/action-receipts", self.key())[0], status)
        first, second = [line for line in self.lines() if line["level"] == "error"]
        self.assertRegex(first["message"], r"^GET /v1/action-receipts failed with RuntimeError at \w+\.py:\d+$")
        self.assertIn("connection lost", second["message"])
        self.assertEqual((first["org_id"], second["org_id"]), ("org-1", "org-1"))
        self.assertEqual([line["status"] for line in self.lines("request")], [500, 503])
        self.assertEqual(self.points()["plotarmor.database.failures"], [({}, 1)])

    def test_a_run_that_cannot_be_judged_is_named_by_its_hash(self) -> None:
        with mock.patch("plotarmor.service.runs.check_run", side_effect=LookupError(SECRET)):
            run_id = self.send("guarded")
            self.call("GET", f"/v1/runs/{run_id}/passport", self.key())
        (line,) = [line for line in self.lines() if line["message"].startswith("a run cannot be judged")]
        self.assertEqual(line["run"], hashlib.sha256(run_id.encode()).hexdigest()[:16])
        self.assertEqual((line["level"], line["org_id"]), ("warning", "org-1"))
        (query,) = re.findall(r"```sql\n(.*?)```", (ROOT / "docs/observability.md").read_text(), re.DOTALL)
        with psycopg.connect(self.admin_url) as connection:
            self.assertEqual(connection.execute(query.replace("...", line["run"])).fetchall(), [(run_id,)])
        self.assertEqual(self.points()["plotarmor.runs.closed"], [({"verdict": "not_judged"}, 1)])

    def test_a_log_call_with_an_exception_and_a_line_break_stays_one_line_without_the_text(self) -> None:
        try:
            raise ValueError(SECRET)
        except ValueError:
            logging.getLogger("plotarmor.service").exception("it\nfailed")
        (line,) = self.lines()
        self.assertEqual(line["message"], "it\nfailed")
        self.assertRegex(line["failure"], r"^ValueError at test_service_observe\.py:\d+$")
        self.assertNotIn(SECRET, self.stream.getvalue())

    def test_nothing_that_a_client_sends_is_told(self) -> None:
        """The secret goes in at every place of a request that the service reads."""
        key = self.key()
        place = f"/v1/runs/{SECRET}"
        claimed = action(SECRET, work_id=SECRET).to_dict()
        body = {"action": claimed, "attempt": attempt(SECRET).to_dict(), "now_ms": NOW}
        for method, path, who, sent in (
            ("POST", "/v1/actions:claim", key, body),
            ("POST", "/v1/actions:claim", key, {**body, SECRET: 1}),
            ("POST", "/v1/actions:claim", key, {**body, "now_ms": SECRET}),
            ("POST", "/v1/actions:claim", key, f'{{"{SECRET}'.encode()),
            ("GET", f"{place}/passport", key, None),
            ("GET", f"{place}/events?cursor={SECRET}", key, None),
            ("GET", f"/v1/passports?{SECRET}={SECRET}", key, None),
            ("GET", f"/v1/passports?agent_name={SECRET}", key, None),
            ("GET", f"/{SECRET}", key, None),
            (SECRET.upper().replace("-", ""), "/v1/key", key, None),
            ("GET", "/v1/key", SECRET, None),
        ):
            headers = {"traceparent": SECRET, "tracestate": f"a={SECRET}", "baggage": f"a={SECRET}", "X-Request-Id": SECRET}
            self.call(method, path, who, sent, **headers)
        self.assertEqual(len(self.lines("request")), 11)
        told = self.told()
        for secret in (SECRET, SECRET.upper().replace("-", ""), key, key.removeprefix("pa_")):
            self.assertNotIn(secret, told)
        # The known bad case: the probe finds the text if a line does hold it.
        logging.getLogger("plotarmor.service").warning("got %s", SECRET)
        self.assertIn(SECRET, self.told())


class SpanTest(ObservedCase):
    def test_the_spans_of_a_request_show_its_steps(self) -> None:
        run_id = self.send("guarded")
        self.requests(1)
        self.spans.clear()
        self.call("GET", f"/v1/runs/{run_id}/passport", self.key(), traceparent=CALLER)
        self.requests(1)
        *steps, request = self.spans.get_finished_spans()
        self.assertEqual((request.name, request.kind), ("GET /v1/runs/{id}/passport", trace.SpanKind.SERVER))
        assert request.attributes is not None and request.parent is not None
        self.assertEqual(request.attributes["http.response.status_code"], 200)
        self.assertEqual(request.attributes["plotarmor.org_id"], "org-1")
        self.assertEqual(f"{request.parent.trace_id:032x}", CALLER.split("-")[1])
        self.assertEqual(f"{request.parent.span_id:016x}", CALLER.split("-")[2])
        self.assertEqual({step.name for step in steps}, {"database transaction", "judge run"})
        for step in steps:
            assert step.parent is not None
            self.assertEqual(step.context.trace_id, request.context.trace_id)
            self.assertEqual(step.parent.span_id, request.context.span_id)
        self.assertEqual(self.lines("request")[-1]["trace_id"], CALLER.split("-")[1])

    def test_the_calls_of_a_guarded_tool_are_in_the_trace_of_the_agent(self) -> None:
        client = self.client()
        armor = Armor(
            "refund-agent", "1", mode="guard", organization=client.org_id, project=client.project_id,
            events=MemoryEvents(), actions=HttpActionStore(client), store_timeout=10,
        )  # fmt: skip
        refund = armor.tool(
            lambda order_id: {"refund_id": "refund-1"}, name="create_refund", side_effect="write",
            identity_fields="order_id", effect_id_field="refund_id", timeout_ms=1_000,
        )  # fmt: skip
        with TracerProvider().get_tracer("agent").start_as_current_span("the agent") as outer:
            with armor.run():
                refund(order_id="order-1")
        spans = self.requests(2, outer.get_span_context().trace_id)
        self.assertEqual([step.name for step in spans], ["POST /v1/actions:claim", "POST /v1/actions:finish"])
        for step in spans:
            assert step.parent is not None
            self.assertEqual(step.parent.span_id, outer.get_span_context().span_id)

    def test_requests_on_one_connection_have_nothing_of_each_other(self) -> None:
        """As behind a proxy that sends the requests of all tenants over one connection. After a large body the
        server goes on in the context of the request that read it."""
        keys = {org: self.key(org) for org in ("org-1", "org-2", "org-3")}
        self.spans.clear()
        connection = http.client.HTTPConnection(urlsplit(self.url).netloc, timeout=30)
        self.addCleanup(connection.close)
        events = [event.to_dict() for event in recorded("guarded")]
        body = json.dumps({"events": events}) + " " * 200_000

        def ask(method: str, path: str, org: str, sent: str | None = None, **more: str) -> None:
            headers = {"Authorization": f"Bearer {keys.get(org, 'wrong')}", "Content-Type": "application/json", **more}
            connection.request(method, path, body=sent, headers=headers)
            connection.getresponse().read()

        ask("POST", f"/v1/runs/{events[0]['run_id']}/events", "org-1", body, traceparent=CALLER)
        for org in ("org-2", "nobody", "org-3", "org-2"):
            ask("GET", "/v1/passports", org)
        requests = self.requests(5)
        self.assertEqual(len(requests), 5)
        self.assertEqual(len({step.context.trace_id for step in requests}), 5)
        self.assertEqual([step.parent for step in requests[1:]], [None] * 4)
        lines = self.lines("request", 5)
        self.assertEqual([line.get("org_id") for line in lines], ["org-1", "org-2", None, "org-3", "org-2"])
        self.assertEqual(len({line["trace_id"] for line in lines}), 5)

    def test_only_a_valid_key_can_join_a_trace(self) -> None:
        for key in (None, "wrong", self.key()):
            self.spans.clear()
            self.call("GET", "/v1/key", key, traceparent=CALLER)
            request = self.requests(1)[0]
            joined = f"{request.context.trace_id:032x}" == CALLER.split("-")[1]
            self.assertEqual(joined, key == self.key())

    def test_a_failure_marks_its_span_without_its_text(self) -> None:
        with mock.patch("plotarmor.service.runs.passport.finalize", side_effect=RuntimeError(SECRET)):
            run_id = self.send("guarded")
            self.assertEqual(self.call("GET", f"/v1/runs/{run_id}/passport", self.key())[0], 500)
        request = self.requests(2)[-1]
        self.assertIs(request.status.status_code, trace.StatusCode.ERROR)
        self.assertNotIn(SECRET, self.told())

    def test_the_health_check_is_told_only_when_it_fails(self) -> None:
        self.call("GET", "/healthz")
        self.assertEqual((self.spans.get_finished_spans(), self.lines()), ((), []))
        with mock.patch.object(self.pool, "anyone", side_effect=StorageError("the database is gone")):
            self.call("GET", "/healthz")
        self.assertEqual([line["status"] for line in self.lines("request", 1)], [503])


class MetricTest(ObservedCase):
    def test_metric_labels_use_fixed_values(self) -> None:
        self.telemetry.count("plotarmor.certificates.failed", 1, reason=SECRET)
        self.assertEqual(self.points()["plotarmor.certificates.failed"], [({"reason": "other"}, 1)])

    def test_metrics_count_the_work_and_name_no_tenant(self) -> None:
        store = HttpActionStore(self.client(timeout=10))
        first = store.claim(action(), attempt(), NOW).record
        store.claim(action(), attempt("call-2"), NOW)
        store.finish(first, "failed", NOW)
        self.assertFalse(store.finish(first, "failed", NOW))  # it has ended, so it does not count again
        for name in ("guarded", "guarded", "unguarded"):
            run_id = self.send(name)
            for _ in range(2):
                self.call("GET", f"/v1/runs/{run_id}/passport", self.key())
        points = self.points()
        self.assertCountEqual(points["plotarmor.claims"], [({"outcome": "run"}, 1), ({"outcome": "wait"}, 1)])
        self.assertEqual(points["plotarmor.writes.ended"], [({"state": "failed", "by": "nobody"}, 1)])
        events = len(recorded("guarded")) + len(recorded("unguarded"))
        self.assertEqual(points["plotarmor.events.stored"], [({}, events)])
        self.assertEqual(points["plotarmor.runs.closed"], [({"verdict": "warn"}, 1), ({"verdict": "block"}, 1)])
        self.assertEqual(points["plotarmor.runs.outcomes"], [({"outcome": "completed"}, 2)])
        self.assertEqual(points["plotarmor.runs.costs"], [({"state": "unknown"}, 2)])
        self.assertEqual(points["plotarmor.receipts.checked"], [({"status": "not_assessed"}, 2)])
        self.assertEqual(
            points["plotarmor.shield.decisions"],
            [({"decision": "run"}, 1), ({"decision": "replay"}, 1)],
        )
        self.assertEqual(points["plotarmor.database.waiting"], [({}, 0)])
        self.assertEqual({labels["state"] for labels, _ in points["plotarmor.database.connections"]}, {"idle", "used"})
        requests = {tuple(labels.values()): count for labels, count in points["http.server.request.duration"]}
        self.assertEqual(requests["GET", "/v1/runs/{id}/passport", 200], 6)
        for name in ("org-1", "project-1", "key-"):
            self.assertNotIn(name, json.dumps(points))


class Collector(BaseHTTPRequestHandler):
    """Takes what a collector of OpenTelemetry would take."""

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.got.append((self.path, self.headers.get("Content-Encoding"), body))  # type: ignore[attr-defined]
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_: Any) -> None:
        pass


class ProcessTest(ServiceCase):
    """The service as it is started, with a collector that is set by the usual variables."""

    def setUp(self) -> None:
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name, "log")

    def start(self, **environment: str) -> ServiceProcess:
        service = ServiceProcess(self.service_url, self.log, **environment)
        self.addCleanup(service.kill)
        self.url = service.start()
        return service

    def test_spans_and_metrics_arrive_at_a_collector(self) -> None:
        collector = HTTPServer(("127.0.0.1", 0), Collector)
        collector.got = []  # type: ignore[attr-defined]
        thread = threading.Thread(target=collector.serve_forever)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(collector.server_close)
        self.addCleanup(collector.shutdown)
        service = self.start(OTEL_EXPORTER_OTLP_ENDPOINT=f"http://127.0.0.1:{collector.server_port}")
        key = self.key()
        self.assertEqual(self.call("GET", "/v1/key", key)[0], 200)
        service.kill(signal.SIGTERM)  # a normal end sends what is left
        got = {path: body for path, coding, body in collector.got if coding is None}  # type: ignore[attr-defined]
        self.assertEqual(sorted(got), ["/v1/metrics", "/v1/traces"])
        traces = ExportTraceServiceRequest.FromString(got["/v1/traces"])
        names = [span.name for r in traces.resource_spans for s in r.scope_spans for span in s.spans]
        self.assertIn("GET /v1/key", names)
        self.assertIn("plotarmor", str(traces.resource_spans[0].resource))
        metrics = ExportMetricsServiceRequest.FromString(got["/v1/metrics"])
        named = [m.name for r in metrics.resource_metrics for s in r.scope_metrics for m in s.metrics]
        self.assertIn("http.server.request.duration", named)
        self.assertNotIn(key.encode(), b"".join(got.values()))
        lines = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([(line["route"], line["org_id"]) for line in lines], [("/v1/key", "org-1")])

    def test_a_collector_that_is_not_there_costs_no_request(self) -> None:
        self.start(OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:9", OTEL_BSP_SCHEDULE_DELAY="50")
        for _ in range(20):
            self.assertEqual(self.call("GET", "/v1/key", self.key())[0], 200)
        for line in self.log.read_text().splitlines():
            json.loads(line)

    def test_the_service_ends_in_time_whatever_the_collector_does(self) -> None:
        """Docker kills after 10 seconds. The collector is not there, or takes the connection and is silent."""
        silent = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(silent.close)
        for port in (9, silent.getsockname()[1]):
            with self.subTest(port=port):
                service = self.start(OTEL_EXPORTER_OTLP_ENDPOINT=f"http://127.0.0.1:{port}")
                self.assertEqual(self.call("GET", "/v1/key", self.key())[0], 200)
                started = time.monotonic()
                service.kill(signal.SIGTERM)
                self.assertLess(time.monotonic() - started, 9)

    def test_a_client_that_never_ends_its_request_does_not_keep_the_service(self) -> None:
        service = self.start()
        address = urlsplit(self.url)
        with socket.create_connection((address.hostname or "", address.port or 0)) as client:
            head = f"POST /v1/actions:find HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {self.key()}\r\n"
            client.sendall(f"{head}Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{{".encode())
            time.sleep(0.5)
            started = time.monotonic()
            service.kill(signal.SIGTERM)
            self.assertLess(time.monotonic() - started, 9)

    def test_the_key_of_the_collector_is_not_in_the_log(self) -> None:
        address = "http://127.0.0.1:9"
        for environment in (
            {"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://user:{SECRET}@127.0.0.1:9/v1/traces?api_key={SECRET}"},
            {"OTEL_EXPORTER_OTLP_ENDPOINT": address, "OTEL_EXPORTER_OTLP_HEADERS": f"api key={SECRET}"},
            {"OTEL_EXPORTER_OTLP_ENDPOINT": address, "OTEL_EXPORTER_OTLP_HEADERS": f"x-api-key: {SECRET}"},
        ):
            with self.subTest(environment=[*environment]):
                self.log.write_text("")
                service = self.start(OTEL_BSP_SCHEDULE_DELAY="50", **environment)
                self.call("GET", "/v1/key", self.key())
                service.kill(signal.SIGTERM)
                log = self.log.read_text()
                self.assertIn("opentelemetry", log, "the library had something to say")
                self.assertNotIn(SECRET, log)


if __name__ == "__main__":
    unittest.main()
