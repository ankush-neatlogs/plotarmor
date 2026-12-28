# Import traces and logs

An agent that did not run through PlotArmor still leaves traces. `plotarmor.ingest` converts those
traces into PlotArmor events. A source gap stays missing. Checks that need missing evidence stay
`not_assessed`. The importer never fills a gap with a guess.

Owner: Adapters lane (`src/plotarmor/ingest/`).

## Interface

```python
from plotarmor.ingest import ImportContext, read

result = read(source_bytes_or_lines, ImportContext(run=run_context, source_name="trace.json"))
```

`read` returns `ImportResult`. It contains the following:

- `format` and `reason`: the chosen format and why detection chose it.
- `events`: canonical `Event` records in sequence order, starting with `run_started`.
- `refs`: one `SourceRef` for each event. Each reference has the source name, place and SHA-256 of
  the original part. `events[i]` belongs to `refs[i]`.
- `problems`: each damaged or unsupported part with a code, message and `SourceRef`.
- `capabilities`: the capability report. `supported` says what the format can show at all.
  `present` says what this source shows. Each gap has `status="not_assessed"` and `cause` is
  `format` or `run`. A format gap and a run gap stay apart.

The mapping for the custom format is `context.mapping`. `validate_mapping` checks it before use and
raises `ValueError` for a missing `kind`, an unknown target, a bad path or a duplicate target.

## Formats

### OpenTelemetry OTLP JSON

Detection chooses `otel` when the root object has `resourceSpans` or `resource_spans`.

```json
{"resourceSpans":[{"scopeSpans":[{"spans":[{"traceId":"t1","spanId":"s1","name":"execute_tool refund",
"startTimeUnixNano":"1700000000000000000","endTimeUnixNano":"1700000000100000000",
"attributes":[
{"key":"gen_ai.operation.name","value":{"stringValue":"execute_tool"}},
{"key":"gen_ai.tool.name","value":{"stringValue":"refund"}},
{"key":"gen_ai.tool.call.id","value":{"stringValue":"call-1"}},
{"key":"gen_ai.tool.call.arguments","value":{"stringValue":"{\"order\":\"o1\"}"}},
{"key":"gen_ai.tool.call.result","value":{"stringValue":"{\"ok\":true}"}}
],"status":{"code":1}}]}]}]}
```

The adapter reads tool execution spans and model spans. Model spans carry `gen_ai.usage.*_tokens`,
`gen_ai.input.messages`, `gen_ai.output.messages` and message events. Errors come from span status,
`error.type`, `error.message`, `gen_ai.tool.call.error` and `exception` events. Parent ids link
spans. An agent span that contains another agent span becomes a `delegation` event.

Can show: tool calls, results, errors, timings, tokens.
Cannot show: idempotency keys, final message, requests, effects. These gaps have `cause="format"`.
The adapter never guesses that the last output is the final message. A tool span without a result
attribute gives no `tool_result` event.

### Structured JSON Lines logs

Detection chooses `jsonl` when each line, or most lines, is a JSON object. A damaged line becomes a
problem and other lines still import.

Each record has a `kind` or `type` field. The adapter accepts these kinds: `tool_call`,
`tool_result`, `message`, `final_message`, `model_usage`, `delegation`, `requests`, `effects_read`.
Timestamps are milliseconds or ISO-8601 text. Arguments, results, messages and payload fields may
hold JSON text. A log wrapper with `message`, `msg` or `body` that holds a JSON object is also read.

```json
{"ts":1700000000000,"kind":"tool_call","call_id":"c1","tool":"refund","arguments":{"order":"o1"},"idempotency_key":"ik-1"}
{"ts":1700000000010,"kind":"tool_result","call_id":"c1","result":{"ok":true},"duration_ms":10}
{"ts":1700000000020,"kind":"message","role":"assistant","message":"Done","final":true}
```

Can show: all nine capability kinds. The source must contain the evidence for `present` to include
it. A missing kind of evidence has `cause="run"`.

### Custom mapped JSON

The user maps source paths to PlotArmor fields. A path is a dotted field path with optional list
indexes. The source is one object or an array of objects. Detection chooses `custom` when the
context supplies a mapping.

Mapping targets include `kind`, `timestamp`, `tool`, `arguments`, `call_id`, `result`, `status`,
`error_code`, `error_message`, `duration_ms`, `idempotency_key`, `model_call_id`, `model`,
`input_tokens`, `output_tokens`, `cached_input_tokens`, `cost_microusd`, `chose`, `message`,
`message_id`, `role`, `final`, `child_run_id`, `child_agent`, `requests`, `tools`, `effects` and
`clipped`. The `kind` target is required.

```json
{"ts": 1700000000000, "type": "tool_call", "id": "c1", "tool": "refund", "args": {"order": "o1"}}
```

```json
{"ts": "timestamp", "type": "kind", "id": "call_id", "tool": "tool", "args": "arguments"}
```

Can show: the capabilities that the mapping can address. For example, a mapping with `result` or
`status` supports results. An unmapped capability has `cause="format"`.

## Damage and failure behavior

Detection refuses unclear input. The result has `format=null` and problem code `unclear_format` with
its reason. No events are made.

The adapter keeps each damaged part as a problem with its place and hash. The rest still imports.
Codes include:

- `malformed_json`, `malformed_line`: the text is not valid JSON. The line hash stays in the ref.
- `missing_parent`, `missing_tool_call_id`, `missing_tool_name`: an id or parent is absent. A call
  without an id gets a deterministic id and a problem. A result without an id is not imported.
- `result_without_call`: a result has no call. No call is invented. The event is not made.
- `call_without_result`: a call has no result. The call event stays and no result is invented.
- `clipped_value`: the source has a clipping marker or a clipped flag. The visible value stays and
  the problem marks it as partial.
- `partial_span`, `missing_duration`, `missing_timestamp`: a span or time is incomplete.
- `invalid_embedded_json`: JSON text inside a log field does not parse.
- `duplicate_span`, `duplicate_call`, `duplicate_result`, `duplicate_record`: a repeated part is
  kept once. Conflicting duplicate spans keep a deterministic first copy.
- `clock_backwards`: a clock runs backwards. The call stays before its result, and the event time
  stays visibly flagged.
- `unknown_span`: a span has no GenAI operation or attributes and is not imported.
- `invalid_token_count`: an unknown token count stays `null`, never zero.

Large payloads follow `Payload.of`: values over 256 KiB become `state="too_large"` with the
SHA-256 of the canonical value. Missing evidence is never a pass.

Contract changes to carry in a later schema card:

- Add an optional `source_ref` field to `Event`. It is the smallest change that lets an event carry
  its own source name, place and hash. Until then `ImportResult.refs` stays next to the event.
- Add `PayloadState.CLIPPED` for a clipped value. Until then a clipped value stays visible with a
  `clipped_value` problem.

## Verification

Prerequisites: Python 3.13, `uv`, and a clean checkout at the working commit.

```sh
uv venv --python 3.13 .venv && uv pip install -e .
.venv/bin/python -m unittest tests.ingest.test_fixtures tests.ingest.test_damage tests.ingest.test_property
.venv/bin/python -m unittest discover -s tests
```

The ingest command prints `Ran 42 tests` and `OK`. The full command prints `Ran 251 tests` and
`OK`. If a test fails, read the problem code and its `SourceRef`. Fix the source or the mapping.
Do not mark the source as complete while a damaged part is open.
