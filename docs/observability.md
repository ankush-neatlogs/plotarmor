# What the service tells about itself (OBS-001, OBS-008, OBS-009)

The PlotArmor service writes a log, and can send trace spans and metrics to a collector of OpenTelemetry. They are about the service: is it up, is it slow, which project gets errors. What an agent did is in its passport and its receipts, and never in here.

Owner: the Service lane. The code is [observe.py](../src/plotarmor/service/observe.py), and [test_service_observe.py](../tests/test_service_observe.py) proves what this page says.

## What none of them hold

- **Nothing that a client sends**: no body, key, header, address or query. The one exception is a valid `traceparent` header, which is a number, and only from a client with a valid key. An address is told as its route, `/v1/runs/{id}/passport`. The test puts a secret in every part of a request that the service reads, and searches all that is told for it.
- **No run id.** People choose run ids, so one can hold a name. A line about a run has the first 16 characters of the SHA-256 of its id. To find the run:

  ```sql
  SELECT run_id FROM plotarmor.records
  WHERE kind = 'Passport' AND left(encode(sha256(convert_to(run_id, 'UTF8')), 'hex'), 16) = '...';
  ```

- **No text of an unknown failure.** It is told by its kind and its place in the code, such as `KeyError at app.py:212`. A failure of the database has the first line that Postgres gave, which names the server and the database and no values.

- **No values from a library.** A line of a library has the pattern of its message, such as `error connecting in %r: %s`, and the place of the failure. The values can hold the address of the collector and its key.

## The log

`serve` writes one JSON object for each line to stderr, with one line for each request:

```json
{"time": "2026-12-29T05:08:45.972+00:00", "level": "info", "logger": "plotarmor.service", "message": "request", "method": "POST", "route": "/v1/runs/{id}/events", "status": 200, "ms": 6.9, "request_id": "ab081047b17c5f82", "org_id": "org-1", "project_id": "project-1", "key_id": "key-d36c79c7898e"}
```

| Field | Present |
|---|---|
| `time`, `level`, `logger`, `message` | Always |
| `request_id` | While a request is answered. The client gets the same one in the header `X-Request-Id` |
| `org_id`, `project_id`, `key_id` | Once the key is known. A request without a valid key has none of them |
| `trace_id` | If the request belongs to a trace |
| `method`, `route`, `status`, `ms`, `error` | On the line of a request. `error` is the code of the answer, such as `not_found` |
| `run` | On a line about one run, as the hash above |
| `failure` | If something failed with an exception: its kind and place |

A health check that succeeds has no line. `serve --log-level warning` leaves out the requests and keeps the failures. Whoever can read this log sees the names of all projects, so give it to the operators of the service only.

## Spans and metrics

They go to the collector that the usual variables of OpenTelemetry name, by OTLP over HTTP:

```sh
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 python -m plotarmor.service serve
```

Without that variable nothing is sent. `OTEL_SERVICE_NAME` (default `plotarmor`), `OTEL_TRACES_SAMPLER`, `OTEL_EXPORTER_OTLP_HEADERS` and the others work as OpenTelemetry documents them, and `OTEL_TRACES_EXPORTER=none` or `OTEL_METRICS_EXPORTER=none` turns one of the two off. If the collector is not there, spans and metrics are dropped, the log says so, and no request waits. At the end the service tries for at most 3 seconds to send what is left. `compose.yaml` hands `OTEL_EXPORTER_OTLP_ENDPOINT` to the service. From inside a container, a collector on the same machine is `http://host.docker.internal:4318` with Docker Desktop.

**Spans.** Each request is one span, named by its method and route, with the status, the organization, the project, the key id and the request id. Below it is a `database transaction` for each transaction after the key was found, the wait for a connection included, and `judge run` when a passport becomes final.

If the program of the agent uses OpenTelemetry, the client sends the current span along, so the claim and the end of a guarded write are in the trace of the agent. Events are sent later from another thread, and are traces of their own.

**Metrics.** They name no organization, project or key: they are read by more people than the log, and each value of a label costs memory. For the numbers of one project, count lines of the log.

| Metric | Labels | What it answers |
|---|---|---|
| `http.server.request.duration`, a histogram in seconds | `http.request.method`, `http.route`, `http.response.status_code` | How many requests, how slow, how many failed. The budget of a guarded write is 40 ms at p95 for its two calls together |
| `plotarmor.claims` | `outcome`: `run`, `replay`, `wait`, `resolve`, `conflict` | How many writes were new, and how many repeats were stopped |
| `plotarmor.writes.ended` | `state`: `done`, `failed`, `uncertain`. `by`: `response`, `read_back`, `person`, `nobody` | How many writes are in doubt. A rise of `uncertain` means that a target system loses answers |
| `plotarmor.events.stored` | | New events. One that was sent twice counts once |
| `plotarmor.runs.closed` | `verdict`: `pass`, `warn`, `block`, `not_judged` | Runs that got their final passport. `not_judged` needs a look at the log |
| `plotarmor.runs.outcomes` | `outcome`: `completed`, `failed`, `cancelled` | How recorded runs ended |
| `plotarmor.runs.costs` | `state`: `known`, `unknown` | Whether the referee has a cost for a finished run |
| `plotarmor.receipts.checked` | `status`: `met`, `not_met`, `not_assessed`, `inconclusive`, `not_applicable` | Receipt checks by status |
| `plotarmor.shield.decisions` | `decision`: Shield decision kinds | Claims that ran, replays and refusals |
| `plotarmor.certificates.failed` | `reason`: certificate failure kinds | Refused or failed certificates |
| `plotarmor.drift.results` | `result`: `met`, `not_met`, `not_assessed`, `inconclusive`, `not_applicable` | Drift checks by result |
| `plotarmor.database.failures` | | Requests that ended with 503 because of the database. **Alert on any** |
| `plotarmor.database.connections` | `state`: `idle`, `used` | How full the pool is |
| `plotarmor.database.waiting` | | Requests that wait for a connection. Above 0 for long, the pool is too small or the database too slow |

The Shield decision labels are `run`, `replay`, `refuse_conflict`, `refuse_uncertain`, `refuse_done`, `not_needed`, `unprotected` and `shield_failed`.
Certificate failure labels use the fixed `VerificationState` values except `valid`, plus `other`.

A counter starts at 0 with the process. Two requests that close the same run at the same moment can both count it.

## In short, for a review

- **Input:** requests to the service, and the environment variables above. **Output:** lines on stderr, and OTLP to one address.
- **Invalid states:** a line of one project with the name of another; a metric with a tenant in it; anything that a client sent, in any of the three; a request that fails or waits because of them. Each has a test.
- **Dependencies:** `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http`, in the extra `service`. FastAPI has telemetry of its own, which stays off: it tells addresses and queries.
- **Not there yet:** a retention of the log (the platform that runs the service does that), dashboards, and an address for Prometheus to read. Prometheus 3 takes OTLP itself.
- **Verify:** `.venv/bin/python -m unittest tests.test_service_observe`
