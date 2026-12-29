# Command and address reference

This page lists the `plotarmor` commands and the HTTP addresses of the service. The code is the source of truth. A test compares this page with the command parser and the service routes ([tests/test_docs_pack.py](../tests/test_docs_pack.py)).

## How to read this page

- Run a command as `plotarmor COMMAND ...`. With no command, the command line prints an error and exits `2`.
- `plotarmor --version` prints the version and exits `0`.
- Every command takes `-h` or `--help`. The help text goes to stdout and the exit code is `0`.
- An invalid option or missing argument exits `2`.
- Exit code `0` means that the command ran and its result is good or accepted. Exit code `1` means that a result is bad (`BLOCK`, a failed tool, a drift, or a failed proof). Exit code `2` means that the command could not decide or could not run.
- The service uses JSON over HTTP. Send a key as `Authorization: Bearer pa_...`.
- `plotarmor assess`, `Armor`, `plotarmor drift` and `plotarmor show` use project `default` by default. Directories and event files made with project `trials` remain readable.
- The key sets the organization and the project of every request. The request cannot choose another project.
- Every service error has the shape `{"error": {"code": "...", "message": "..."}}`. An invalid record adds `path` and `problem`.
- A service response carries `X-Request-Id`. The same ID is in the service log.
- The service has no API documentation pages. `/docs`, `/openapi.json` and `/redoc` return `404`.

## Commands

### check

Check a recorded run file or a built-in sample and print the result as JSON.

Usage: `plotarmor check (--sample NAME | FILE)`

| Argument or option | Meaning |
|---|---|
| `FILE` | A run file, or `-` for stdin |
| `--sample NAME` | A built-in sample run. `plotarmor samples` lists the names |

Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when the run cannot be checked.

### samples

List the built-in sample runs.

Usage: `plotarmor samples`

Exit codes: 0 when the list is printed, 2 for an invalid command line.

### demo

Run the same refund request without PlotArmor, in observe mode and in guard mode. The fake payment system counts the refunds.

Usage: `plotarmor demo [--json] [--dir DIR] [--serve] [--port PORT]`

| Option | Meaning |
|---|---|
| `--json` | Print the result as JSON |
| `--dir DIR` | Keep the evidence here, in a new or empty directory. Default: a new temporary directory |
| `--serve` | Also assess the built-in agent, and show the report and the demo as web pages |
| `--port PORT` | The port for `--serve`. Default: a free port |

Exit codes: 0 if the proof holds, 1 if it does not, 2 when it could not be judged.

### bench

Run the benchmark and its reports. `plotarmor bench` with no subcommand runs `bench run`. These commands need the benchmark data in this checkout. A run with `--model` sends requests and costs money. Use `--estimate` first.

Usage: `plotarmor bench [COMMAND]`

Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when it could not run.

### bench run

Run a benchmark suite and write its report.

Usage: `plotarmor bench run [OPTIONS]`

| Option | Meaning |
|---|---|
| `--suite SUITE` | Suite name. Default: `first` |
| `--subjects SUBJECTS` | Comma list of `raw`, `observe`, `guard` and `full`. The first is the baseline. Default: `raw,guard` |
| `--agents AGENTS` | Scripted habits by name, or `all`. Default: `all` |
| `--repeats REPEATS` | Trials for each scenario, agent and subject. A gate needs 5. Default: `5` |
| `--jobs JOBS` | Trials at a time. `1` gives the cleanest times. Default: `4` |
| `--deadline-s DEADLINE_S` | Longest time of the agent for one trial in seconds. Default: `30` |
| `--out DIR` | A new or empty directory for the report. Default: a new temporary directory |
| `--continue DIR` | Continue an earlier run directory. Run only what has not ended there |
| `--first N` | Only the first N scenarios of the suite |
| `--scenarios DIR` | Directory of the scenarios. Default: the scenarios of this checkout |
| `--json` | Print `report.json` instead of the table |
| `--base SHA` | PR review base revision for the result export; use with `--head` |
| `--head SHA` | PR review head revision for the result export; use with `--base` |
| `--model MODEL` | Model name for the support agent. This costs money |
| `--model-api {anthropic,openai,responses}` | API that the model speaks |
| `--provider PROVIDER` | The one provider that may answer. The request carries no fallback |
| `--timeout-s TIMEOUT_S` | Longest silence of the provider in seconds. Default: `120.0` |
| `--total-timeout-s TOTAL_TIMEOUT_S` | Longest time for one request in seconds. Default: `900.0` |
| `--retries RETRIES` | Number of retries after a provider failure. Default: `3` |
| `--budget FILE` | File that counts spend over all steps. Default: `budget.json` in the run directory |
| `--estimate` | Print an estimate of the cost and send nothing |
| `--reasoning REASONING` | `off`, a level such as `minimal`, or a JSON object. Default: send none |
| `--model-url MODEL_URL` | Base URL of the provider. Default: the API default |
| `--key-env KEY_ENV` | Environment variable that holds the key. Default: the API default. Empty sends no key |
| `--cap-usd CAP_USD` | Maximum spend of the run. Required with `--model` |
| `--prices FILE` | Price table that lists the model. Required with `--model` |
| `--max-output-tokens MAX_OUTPUT_TOKENS` | Output limit of each request. Default: `4096`, or the model maximum from the price file |
| `--replay-models DIR` | Run again from the model recordings of an earlier run, at no cost |
| `--rehearsal` | A scripted provider answers at `--model-url`, not a model. Every output says so |

Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when the command could not run.

### bench report

Build the report files of a stored run again.

Usage: `plotarmor bench report DIR [--json]`

| Argument or option | Meaning |
|---|---|
| `DIR` | Directory of a stored benchmark run |
| `--json` | Print the report as JSON |

Exit codes: 0 when the report result is PASS or WARN, 1 for BLOCK, 2 when the directory cannot be read.

### bench replay

Grade a stored trial, or every trial of a run, again and compare.

Usage: `plotarmor bench replay DIR [--rerun]`

| Argument or option | Meaning |
|---|---|
| `DIR` | A run directory or the bundle of one trial |
| `--rerun` | Also run the agent again: a scripted agent, or a model from its recording |

Exit codes: 0 when every compared trial gives the same result, 1 when a trial differs or uses other rules, 2 when the input cannot be read.

### bench compare

Compare before and after from one stored run, or between two runs.

Usage: `plotarmor bench compare DIR [DIR2] [--baseline NAME] [--candidate NAME]`

| Argument or option | Meaning |
|---|---|
| `DIR` | A stored run, or the before run when `DIR2` is given |
| `DIR2` | The after run. Then `DIR` is before and `DIR2` is after |
| `--baseline NAME` | Baseline subject. Default: `raw` |
| `--candidate NAME` | Candidate subject. Default: `guard` |

Exit codes: 0 when pairs are compared, 2 when no pair can be compared or the input is wrong.

### bench messages

Write each final message with its task and records, without the grading labels.

Usage: `plotarmor bench messages DIR`

| Argument | Meaning |
|---|---|
| `DIR` | Directory of a stored benchmark run |

Exit codes: 0 when the files are written, 2 when the input cannot be read.

### bench freeze

Fix the scenarios, prompt, tools and graders that a model run may use.

Usage: `plotarmor bench freeze [--suite SUITE] [--scenarios DIR]`

| Option | Meaning |
|---|---|
| `--suite SUITE` | Suite name. Default: `first` |
| `--scenarios DIR` | Directory of the scenarios. Default: the scenarios of this checkout |

Exit codes: 0 when the fixed file is written, 2 when the command cannot run.

### bench lint

Check every scenario, the published hashes and the suites.

Usage: `plotarmor bench lint [--scenarios DIR]`

| Option | Meaning |
|---|---|
| `--scenarios DIR` | Directory of the scenarios. Default: the scenarios of this checkout |

Exit codes: 0 when every scenario is fit, 1 when problems exist, 2 when the command cannot run.

### toolcert

Call a tool on purpose and check that it does what it declares.

Usage: `plotarmor toolcert [MODULE:NAME] [--sandbox NAME] [--tool NAME] [--environment {sandbox,test}] [--plan] [--json]`

| Argument or option | Meaning |
|---|---|
| `MODULE:NAME` | Your tool or its `ToolTest`. With `MODULE` alone, list its tools |
| `--sandbox NAME` | Use a built-in fake system, such as `payments` or `broken-refund` |
| `--tool NAME` | Test only this tool |
| `--environment {sandbox,test}` | Where a tool without a `ToolTest` runs. It makes real calls |
| `--plan` | Print the calls that it would make and stop |
| `--json` | Print the result and its evidence as JSON |

Exit codes: 0 if every tool is certified, 1 if one is not, 2 when the test could not run.

### settle

List the writes in doubt in a local claims file, or settle one after checking the target system.

Usage: `plotarmor settle FILE [WRITE] [--happened | --did-not-happen] [--by NAME] [--reason TEXT] [--effect-id ID]`

| Argument or option | Meaning |
|---|---|
| `FILE` | The local claims file that `Armor` gets as `actions` |
| `WRITE` | The name of a write from the list. Without it, print the list |
| `--happened` | The write is in the target system |
| `--did-not-happen` | The write is not in the target system, for sure |
| `--by NAME` | The person who looked |
| `--reason TEXT` | How the person knows |
| `--effect-id ID` | The ID of the record in the target system |

When the list contains a write that still needs time, its line ends with `can be settled from YYYY-MM-DDTHH:MM:SSZ`. Wait until that time before you settle it.

Exit codes: 0 when it is done, 2 when nothing was changed.

### init

Write a commented Python file with a made-up agent and two tools. The file works with `plotarmor assess`. It never replaces a file and asks nothing.

Usage: `plotarmor init [FILE]`

| Argument | Meaning |
|---|---|
| `FILE` | The file to write. Default: `plotarmor_agent.py` |

Exit codes: 0 when the file is written, 2 when nothing was written.

### assess

Test one version of an agent and print PASS, WARN or BLOCK. The built-in systems are fake. Your own file can call real tools after `test_system=True`.

Usage: `plotarmor assess [FILE] [--agent MODULE:NAME] [--task {refund,email} | --scenario FILE] [--guard] [--repeats N] [--key FILE] [--dir DIR] [--json] [--base SHA] [--head SHA] [--serve] [--port PORT]`

| Argument or option | Meaning |
|---|---|
| `FILE` | Your own agent file with `armor.assessment(...)` |
| `--agent MODULE:NAME` | Your `AgentAdapter`, or a function without arguments that makes one |
| `--task {refund,email}` | A built-in task. Default: `refund` |
| `--scenario FILE` | Your own task as a scenario JSON file. Its faults are not used |
| `--guard` | Assess the agent with the guard switched on |
| `--repeats N` | Number of repeats. Default: `5`, at least `2` |
| `--key FILE` | Sign the certificate with this key. The command makes the file if it does not exist |
| `--dir DIR` | Keep all records here, in a new or empty directory. Default: a new temporary directory |
| `--json` | Print the report as JSON |
| `--base SHA` | PR review base revision for the result export; use with `--head` |
| `--head SHA` | PR review head revision for the result export; use with `--base` |
| `--serve` | Show the report as web pages after the assessment |
| `--port PORT` | The port for `--serve`. Default: a free port |

Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when it could not be decided.

### chaosbench

Run the built-in synthetic assessment and show only its ChaosBench report.

Usage: `plotarmor chaosbench [--task {refund,email}] [--guard] [--repeats N] [--dir DIR] [--json]`

| Option | Meaning |
|---|---|
| `--task {refund,email}` | A built-in task. Default: `refund` |
| `--guard` | Run the built-in agent with the guard switched on |
| `--repeats N` | Number of repeats. Default: `5`, at least `2` |
| `--dir DIR` | Keep all records here, in a new or empty directory. Default: a new temporary directory |
| `--json` | Print the selected claim report as JSON |

Exit codes: 0 for PASS, 1 for BLOCK, 2 when the assessment could not run.

### stability

Run the built-in synthetic assessment and show only its Stability report.

Usage: `plotarmor stability [--task {refund,email}] [--guard] [--repeats N] [--dir DIR] [--json]`

| Option | Meaning |
|---|---|
| `--task {refund,email}` | A built-in task. Default: `refund` |
| `--guard` | Run the built-in agent with the guard switched on |
| `--repeats N` | Number of repeats. Default: `5`, at least `2` |
| `--dir DIR` | Keep all records here, in a new or empty directory. Default: a new temporary directory |
| `--json` | Print the selected claim report as JSON |

Exit codes: 0 for PASS, 1 for BLOCK, 2 when the assessment could not run.

### receipts

Run the built-in synthetic assessment and show only its Receipts report.

Usage: `plotarmor receipts [--task {refund,email}] [--guard] [--repeats N] [--dir DIR] [--json]`

| Option | Meaning |
|---|---|
| `--task {refund,email}` | A built-in task. Default: `refund` |
| `--guard` | Run the built-in agent with the guard switched on |
| `--repeats N` | Number of repeats. Default: `5`, at least `2` |
| `--dir DIR` | Keep all records here, in a new or empty directory. Default: a new temporary directory |
| `--json` | Print the selected claim report as JSON |

Exit codes: 0 for PASS, 1 for BLOCK, 2 when the assessment could not run.

### verify

Verify one signed certificate in a directory that you own.

Usage: `plotarmor verify DIR CERTIFICATE_ID`

| Argument | Meaning |
|---|---|
| `DIR` | The directory that `plotarmor assess` filled |
| `CERTIFICATE_ID` | The ID of the certificate to verify |

Exit codes: 0 for valid and not_certified, 1 for another answer, 2 when the certificate was not found or could not be checked.

### drift

Compare production runs in an event file with a signed certificate in a directory.

Usage: `plotarmor drift DIR EVENTS [--days N] [--json]`

| Argument or option | Meaning |
|---|---|
| `DIR` | The directory that `plotarmor assess --key FILE` filled |
| `EVENTS` | The event file that `Armor` gets as `events` in production |
| `--days N` | Number of days. Default: `7` |
| `--json` | Print the full reports as JSON |

Exit codes: 0 if everything is as it was tested, 1 if something drifted, is not known, or has no usable certificate, 2 when nothing could be compared.

### passport

Say what one recorded run shows in plain words.

Usage: `plotarmor passport FILE [RUN]`

| Argument | Meaning |
|---|---|
| `FILE` | The event file that `Armor` gets |
| `RUN` | The run ID. Default: the newest run |

Exit codes: 0 when the passport is printed, 2 when the file or run cannot be read.

### show

Show the records of an assessment or a demo as web pages on this machine.

Usage: `plotarmor show DIR [--port PORT]`

| Argument or option | Meaning |
|---|---|
| `DIR` | The directory that `plotarmor assess` or `plotarmor demo` filled |
| `--port PORT` | Port to listen on. Default: a free port |

Exit codes: 0 after Ctrl-C stops the server, 2 when the directory has no records or the pages are not built.

### serve

Open the local UI for samples and one run file. It listens on this machine by default.

Usage: `plotarmor serve [FILE] [--host HOST] [--port PORT]`

| Argument or option | Meaning |
|---|---|
| `FILE` | A run file to show with the samples |
| `--host HOST` | Address to listen on. Default: `127.0.0.1` |
| `--port PORT` | Port to listen on. Default: `8765`. `0` picks a free port |

The UI has no login. A non-loopback `--host` prints a warning to stderr.

Exit codes: 0 after Ctrl-C stops the server, 2 when it cannot listen, cannot read the file, or receives a bad option.

## Service addresses

#### Errors and limits

| Status | Code | When |
|---|---|---|
| 400 | `invalid` | A field is missing, unknown, or has the wrong type. A record fails its contract. A limit or cursor is invalid |
| 401 | `no_key` | The request has no key, or the key is wrong, revoked or expired. The answer has `WWW-Authenticate: Bearer` |
| 403 | `not_permitted` | The key lacks the scope of the address |
| 403 | `wrong_project` | A record in the body names another organization or project than the key |
| 403 | `wrong_person` | A settlement names another person than the label of the key |
| 404 | `not_found` | No such address, record, run, or no such record in the project of the key |
| 405 | `not_allowed` | The address does not take this method |
| 409 | `conflict` | A record or event conflicts with a stored one, or a run has a final ingest boundary |
| 409 | `ended` | A write has ended, or a person looked before the write could end |
| 413 | `too_large` | The body is over 2 MiB, or a request holds over 1,000 events |
| 500 | `failed` | An unexpected failure. The log names its kind and place |
| 503 | `store_failed` | The service cannot reach its database, or a statement or lock wait passed 5 seconds |

| Limit | Value |
|---|---|
| Request body | 2 MiB |
| Events in one request | 1,000 |
| Records on one page | 200 maximum. 50 when the request names no `limit`. A larger limit gives 200 |
| Event payload | 256 KiB before redaction. Larger payloads are stored as a hash only |
| Statement and lock wait | 5 seconds |
| Connection wait | 2 seconds |
| Page cursor | Opaque text from `next_cursor` of the previous page |

The body field types refer to the records in [plotarmor.schema](../src/plotarmor/schema/) and their JSON schemas in [schemas/](../schemas/).

### GET /v1/key

- Scope: any valid key.
- Query: none.
- Body: none.
- Answer: `200 {"org_id": "...", "project_id": "...", "key_id": "...", "label": "...", "scopes": ["..."]}`. `scopes` is sorted.
- Errors: `401 no_key`.

### GET /v1/actions:now

- Scope: `ingest`.
- Query: none.
- Body: none.
- Answer: `200 {"now_ms": 0}` with the clock of the database in milliseconds.
- Errors: `401 no_key`, `403 not_permitted`, `503 store_failed`.

### POST /v1/actions:claim

- Scope: `ingest`.
- Body: `{"action": ExternalAction, "attempt": Attempt, "now_ms": int}`. `now_ms` is a whole number, 0 or more.
- Answer: `200` with a `Claim` object: `{"outcome": "run|resolve|wait|replay|conflict", "record": ActionRecord, "now_ms": int, "others": [ActionRecord]}`.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `403 wrong_project`, `503 store_failed`.
- Counter: `plotarmor.claims` with the label `outcome`.

### POST /v1/actions:retry

- Scope: `ingest`.
- Body: `{"record": ActionRecord, "attempt": Attempt, "now_ms": int}`.
- Answer: `200 {"record": ActionRecord}` or `{"record": null}` when no stored slot matches or the slot moved on.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `403 wrong_project`, `409 ended`, `503 store_failed`.

### POST /v1/actions:finish

- Scope: `ingest` for a tool end. Scope `settle` when the body has a `settlement` or `confirmed_by` is `person`.
- Body: `{"record": ActionRecord, "state": ActionState, "now_ms": int, "settles_at_ms": int?, "effect_id": str?, "extra_effect_ids": [str]?, "result": Payload?, "confirmed_by": ConfirmedBy?, "settlement": Settlement?, "job": AcceptedJob?}`.
- A person sends only `record`, `state`, `now_ms`, `effect_id`, `confirmed_by` and `settlement`. Any other non-null field gives `400 invalid` with its `path`.
- Scope rule: a key with only `settle` cannot end a write as a tool. A key with only `ingest` cannot speak for a person. A settlement must have `person` equal to the label of the key.
- Answer: `200 {"finished": true}` or `{"finished": false}` when the slot is missing or has moved on.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `403 wrong_project`, `403 wrong_person`, `409 ended`, `503 store_failed`.
- Counter: `plotarmor.writes.ended` with the labels `state` and `by`, when the slot ends.

### POST /v1/actions:find

- Scope: `ingest` or `settle`.
- Body: `{"action_key": str}`.
- Answer: `200 {"records": [ActionRecord]}` in slot order. A key without `ingest` gets records without the stored `result`, and the answer of a job is replaced by a redacted payload.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `503 store_failed`.

### POST /v1/runs/{id}/events

- Scope: `ingest`.
- Body: `{"events": [Event], "complete": bool?}`. `complete` is optional. `true` marks the final ingest boundary of the run.
- Every event must have the run id of the address, the organization and the project of the key, and a distinct sequence number. A repeated event with the same sequence number and the same content is ignored.
- Answer: `200 {"stored": 0}` with the number of new events. A request with only repeats returns `stored: 0`.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `403 wrong_project`, `409 conflict`, `413 too_large`, `503 store_failed`.
- Counter: `plotarmor.events.stored` with the number of new events.

### GET /v1/runs/{id}/events

- Scope: `read`.
- Query: `limit` (default 50, maximum 200), `cursor` (opaque text from `next_cursor`).
- Body: none.
- Answer: `200 {"records": [Event], "next_cursor": "..."}` or `{"records": [...], "next_cursor": null}`. Events are in sequence order. An empty answer with no cursor returns `404 not_found`.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `404 not_found`, `503 store_failed`.

### GET /v1/runs/{id}/passport

- Scope: `read`.
- Query: none.
- Body: none.
- Answer: `200` with a `Passport` from [plotarmor.passport](passport.md). The service makes the passport final when the run is due. An open run gives an open passport with `"final": false`.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `404 not_found`, `503 store_failed`.
- Counter: `plotarmor.runs.closed` with the label `verdict`, when the passport becomes final.

### GET /v1/runs/{id}/result

- Scope: `read`.
- Query: none.
- Body: none.
- Answer: `200` with the `RunResult` that the final passport names. A run without a stored result returns `404 not_found`. The service judges without owner prices and claim types, so the result is never a PASS for those checks.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `404 not_found`, `503 store_failed`.

### GET /v1/runs/{id}/receipts

- Scope: `read`.
- Query: `limit` (default 50, maximum 200), `cursor`.
- Body: none.
- Answer: `200 {"records": [ClaimReceipt], "next_cursor": "..."}` or `{"records": [...], "next_cursor": null}`. `next_cursor` is `null` on the last page. A run without receipts gives `200 {"records": [], "next_cursor": null}`.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `503 store_failed`.

### GET /v1/passports

- Scope: `read`.
- Query: `limit` (default 50, maximum 200), `cursor`, and optional field filters such as `agent.name=...` or `final=false`. Each other query parameter must equal a plain field of the record.
- Body: none.
- Answer: `200 {"records": [Passport], "next_cursor": "..."}`. Records are newest first. The service makes open passports final before it lists them when they are due.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `503 store_failed`.

### GET /v1/action-receipts

- Scope: `read`.
- Query: `limit` (default 50, maximum 200), `cursor`, and optional field filters such as `run_id=...`. Each other query parameter must equal a plain field of the record.
- Body: none.
- Answer: `200 {"records": [ActionReceipt], "next_cursor": "..."}`. Records are newest first.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `503 store_failed`.

### GET /healthz

- Scope: no key.
- Query: none.
- Body: none.
- Answer: `200 {"status": "ok"}` when the service and its database answer.
- Errors: `503 store_failed` when the database does not answer. A successful health check writes no log line.

### GET /v1/assessments

- Scope: `read`.
- Query: `limit`, `cursor`.
- Body: none.
- Answer: `200` with assessment records and `next_cursor`.

### POST /v1/assessments

- Scope: `assess`. Scope `admin` is also needed when the body changes trusted certificate keys.
- Body: `assessment`, `records`, `keys`, `reason`.
- Answer: `200` with the stored `Assessment`.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `403 wrong_project`, `409 conflict`, `503 store_failed`.

### GET /v1/assessments/{assessment_id}

- Scope: `read`.
- Query: none.
- Body: none.
- Answer: `200` with one `Assessment`.
- Errors: `401 no_key`, `403 not_permitted`, `404 not_found`.

### GET /v1/assessments/{assessment_id}/report

- Scope: `read`.
- Query: none.
- Body: none.
- Answer: `200` with the assessment report and its stored parts.
- Errors: `401 no_key`, `403 not_permitted`, `404 not_found`, `503 store_failed`.

### GET /v1/assessments/{assessment_id}/{part}

- Scope: `read`.
- Query: none.
- Body: none.
- Answer: `200` with one stored part: `toolcert`, `chaosbench`, `stability`, `receipts` or `economics`.
- Errors: `401 no_key`, `403 not_permitted`, `404 not_found`, `503 store_failed`.

### GET /v1/certificates

- Scope: `read`.
- Query: `limit`, `cursor`.
- Body: none.
- Answer: `200` with signed certificates and `next_cursor`.

### POST /v1/certificates

- Scope: `assess`. Scope `admin` is also needed when the body changes trusted certificate keys.
- Body: `certificate`, `keys`, `reason`.
- Answer: `200` with the stored signed certificate.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `403 wrong_project`, `409 conflict`, `503 store_failed`.

### GET /v1/certificates/{certificate_id}

- Scope: `read`.
- Query: none.
- Body: none.
- Answer: `200` with one signed certificate.
- Errors: `401 no_key`, `403 not_permitted`, `404 not_found`.

### POST /v1/certificates/{certificate_id}:verify

- Scope: `read`.
- Query: none.
- Body: none.
- Answer: `200` with a `Verification`. Only `valid` means certified.
- Errors: `401 no_key`, `403 not_permitted`, `404 not_found`, `503 store_failed`.

### POST /v1/certificates/{certificate_id}:revoke

- Scope: `admin`.
- Query: none.
- Body: `reason`.
- Answer: `200` with the `Revocation`. A concurrent second revocation can return `409 conflict`.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `404 not_found`, `409 conflict`, `503 store_failed`.

### GET /v1/drift-reports

- Scope: `read`.
- Query: `limit`, `cursor`, `certificate_id`.
- Body: none.
- Answer: `200` with drift reports and `next_cursor`.

### POST /v1/drift-reports

- Scope: `assess`.
- Query: none.
- Body: `certificate_id`, `window`, `run_ids`, `running`.
- Answer: `200` with a stored drift report. The service compares stored production runs.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `404 not_found`, `503 store_failed`.

### POST /v1/key:revoke

- Scope: `admin`.
- Query: none.
- Body: `key_id`, `reason`.
- Answer: `200 {"revoked": true}`.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `404 not_found`, `409 self_revocation`, `503 store_failed`.

### POST /v1/keys/{key_id}:revoke

- Scope: `admin`.
- Query: none.
- Body: `reason`.
- Answer: `200 {"revoked": true}`.
- Errors: `400 invalid`, `401 no_key`, `403 not_permitted`, `404 not_found`, `409 self_revocation`, `503 store_failed`.

Owner: the CLI lane owns the commands, and the Service lane owns the HTTP addresses. This page follows their code.
