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
- `events`: canonical `Event` records in sequence order, starting with `run_started`. Each event
  has a contract `source_ref` with the source name, position text and SHA-256 of the original part.
  There is no side reference table.
- `problems`: each damaged or unsupported part with a code, message and source place with SHA-256.
- `capabilities`: the capability report. `supported` says what the format can show at all.
  `present` says what this source shows. Each gap has `status="not_assessed"` and `cause` is
  `format` or `run`. A format gap and a run gap stay apart.

The mapping for the custom format is `context.mapping`. `validate_mapping` checks it before use and
raises `ValueError` for a missing `kind`, an unknown target, a bad path or a duplicate target.
`context.trace_id` names the one trace to import. Without it, a source with more than one trace id
is refused with `multiple_traces` and the list of ids. JSON Lines and custom records accept
`trace_id` or `traceId`. If the source names a trace, the importer excludes records without a trace
id. OTLP spans always need a trace id. If both `traceId` and `trace_id` name different traces,
the importer rejects the span before it checks for duplicates. Logs and custom records without
any trace ids still import when you do not select a trace.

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

Output messages with a part such as `{"type":"tool_call","id":"call-9"}` put `call-9` into
`ModelUsage.chose`. Text that quotes a tool call does not count as a choice. A sibling tool span
with that call id links normally. A chosen id with no execution span gets a `tool_call_without_span`
problem. When a tool call has no id, its span identifies the execution, not its arguments.

Can show: tool calls, results, errors, timings, tokens.
Cannot show: idempotency keys, final message, requests, effects. These gaps have `cause="format"`.
The adapter never guesses that the last output is the final message. A tool span without an end time
gives no `tool_result` event. A span attribute such as `plotarmor.clipped`, `clipped` or `truncated`
marks the payloads as `clipped`. An attribute such as `plotarmor.simulated` or `plotarmor.replayed`
keeps the call out of the real events. An exception event on a span with status OK keeps the result
and reports `conflicting_span_outcome`.

### Structured JSON Lines logs

Detection chooses `jsonl` when each line, or most lines, is a JSON object. A damaged line becomes a
problem and other lines still import.

Each record has a `kind` or `type` field. The adapter accepts these kinds: `tool_call`,
`tool_result`, `message`, `final_message`, `model_usage`, `delegation`, `requests`, `effects_read`.
Timestamps are milliseconds or ISO-8601 text with a time zone. A missing, invalid or naive
timestamp stores `null`, not zero. Arguments, results, messages and payload fields may hold JSON
text. A log wrapper with `message`, `msg` or `body` that holds a JSON object is also read. Fields
`clipped` or `truncated` mark payloads as `clipped`. Fields `simulated` or `replayed` keep the call
out of the real events. A zero token count or cost means unknown and stays `null`.

```json
{"ts":1700000000000,"kind":"tool_call","call_id":"c1","tool":"refund","arguments":{"order":"o1"},"idempotency_key":"ik-1"}
{"ts":1700000000010,"kind":"tool_result","call_id":"c1","result":{"ok":true},"duration_ms":10}
{"ts":1700000000020,"kind":"message","role":"assistant","message":"Done","final":true}
```

Can show: all nine capability kinds. The source must contain the evidence for `present` to include
it. A missing kind of evidence has `cause="run"`. For both logs and custom records, an
`effects_read` record with `tools=["refund"]` and `effects=[]` reports zero effects for `refund`.
A missing list, a clipped empty list or a list with only invalid items does not show zero effects.

### Custom mapped JSON

The user maps source paths to PlotArmor fields. A path is a dotted field path with optional list
indexes. The source is one object or an array of objects. Detection chooses `custom` when the
context supplies a mapping.

Mapping targets include `kind`, `trace_id`, `timestamp`, `tool`, `arguments`, `call_id`, `result`, `status`,
`error_code`, `error_message`, `duration_ms`, `idempotency_key`, `model_call_id`, `model`,
`input_tokens`, `output_tokens`, `cached_input_tokens`, `cost_microusd`, `chose`, `message`,
`message_id`, `role`, `final`, `child_run_id`, `child_agent`, `requests`, `tools`, `effects`,
`clipped`, `simulated` and `replayed`. The `kind` target is required.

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
- `too_deep`: a JSON value or document is nested more than 100 levels. The importer bounds the walk
  and keeps the rest. The affected payload is `not_json` or source refs use the whole source.
- `multiple_traces`, `trace_not_found`, `missing_trace_id`: a source holds several trace ids and
  the caller names none, the named id is absent, or a record has no trace id.
- `conflicting_trace_id`: the record and its wrapper or mapped field name different traces. The
  importer excludes that record.
- `tool_call_without_span`: a model turn asks for a tool call id with no execution span.
- `result_without_call`: a result has no call. No call is invented. The event is not made.
- `call_without_result`: a call has no result. The call event stays and no result is invented.
- `clipped_value`: the source has a clipping marker or a clipped flag. The payload state is
  `clipped`, the visible value stays, and the problem marks the place. If copies of a call or
  result disagree about clipping, the importer reports a conflict and keeps the clipped copy.
  For duplicate OTLP spans, it checks the span flags and all supported tool payload aliases before it
  selects a copy. The source reference identifies the selected copy.
- `conflicting_tool_payload`: an OTLP tool span has two supported aliases for its arguments or
  result that disagree. The span is not imported. Another copy without the conflict can still be
  imported.
- `redacted_value`: a payload holds a `[redacted]` placeholder. The payload state is `redacted`,
  the named fields are not whole, and the problem marks the place.
- `conflicting_message`, `conflicting_final_message`, `conflicting_usage`,
  `conflicting_delegation`, `conflicting_effect`, `conflicting_call`, `conflicting_request`,
  `conflicting_results`: records with the same id differ. One deterministic copy is kept and a
  conflict is reported. A conflicting final message is stored as not final.
- `conflicting_retry`: calls at the same time form a cycle of `retry_of` links. For links without
  a cycle, the importer puts the original call before the retry without changing either timestamp.
- `conflicting_span_outcome`: a span has status OK and an exception event. The result stays and the
  problem reports the conflict.
- `simulated_tool_call`: the call is marked simulated or replayed. No `tool_call` or `tool_result`
  event is made. The tool did not run as a production call.
- `final_message_is_tool_result`: a final message equals a tool result. It is stored as not final,
  so `to_run` gives `final_message=null` and the claims check stays `not_assessed`.
- `partial_span`, `missing_duration`, `missing_timestamp`: a span, time or duration is incomplete.
  A missing timestamp or duration stores `null`, with `source_ref`. A span without an end time
  gives no `tool_result`.
- `invalid_embedded_json`: JSON text inside a log field does not parse.
- `invalid_request`, `invalid_requests`: a request item is malformed. A requests record with only
  invalid items stays unknown, not empty.
- `duplicate_span`, `duplicate_call`, `duplicate_result`, `duplicate_record`: an equal repeated
  part is kept once. Conflicting duplicate spans keep a deterministic copy. If duplicate OTLP copies
  have clipped evidence in different tool payloads, no copy is imported. Each copy gets
  `conflicting_duplicate_span`.
- `clock_backwards`: a clock runs backwards. The call stays before its result, and the event time
  stays visibly flagged.
- `unknown_span`: a span has no GenAI operation or attributes and is not imported.
- `invalid_token_count`: an invalid token count stays `null`. A zero token count or cost is also
  unknown, never zero.

**Secrets.** An import keeps to the rule of the recorder ([wrapping-tools.md](wrapping-tools.md#what-is-not-covered)).
Values under names such as `db_password` or `Authorization`, and tokens, passwords in addresses and
private keys in free text, do not reach an event. They are taken out of arguments, results, messages, requests, effects and error texts.
The payload is then `redacted` and lists what is gone. A `clipped` one has `[redacted]` in its place. An error text is cut after 4,000 characters. A
trace does not say which other fields its owner wants to keep out, so remove those from the source first.

Large payloads follow `Payload.of`: values over 256 KiB become `state="too_large"` with the
SHA-256 of the canonical value. Missing evidence is never a pass.

The event contract now carries `Event.source_ref` and `PayloadState.CLIPPED`. The importer uses
both. The contract has no state for a simulated or replayed call, so the importer records a
`simulated_tool_call` problem and makes no call events.

## Verification

Prerequisites: Python 3.13, `uv`, and a clean checkout at the working commit.

```sh
uv sync --locked --group dev --python 3.13
.venv/bin/python -m unittest discover -s tests/ingest
```

Discovery runs all ingest test modules. Check that the command ends with `OK`.
If a test fails, read the problem code and its source position. Repair the source or the mapping.
Do not mark the source as complete while a damaged part is open.
For the full repository check, follow the instructions for `scripts/check.sh` in `AGENTS.md`.
