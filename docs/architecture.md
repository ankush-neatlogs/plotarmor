# PlotArmor architecture

[product-promise.md](product-promise.md) says what PlotArmor promises. This document says how it is built, who builds which part, and why. Shapes are in code, and the code wins if the two differ: [`plotarmor.schema`](../src/plotarmor/schema/) holds the records, and [`plotarmor.interfaces`](../src/plotarmor/interfaces.py) what the lanes implement for each other.

## 1. Components

```mermaid
flowchart LR
  subgraph process["The agent's process"]
    agent[Agent] --> chain["Recorder > Shield > Faults"] --> tool[Tool]
    chain --> events[(Events)]
    chain --> claims[(Action claims)]
  end
  tool --> target[(Target system or sandbox)]
  target -- read-back --> chain
  events --> referee[Referee]
  referee --> results["Receipts, economics, passport"]
  results --> assess["Assessment"] --> cert["Signed certificate"]
  cert --> drift[Drift] --> assess
  results --> records[(Records)]
  assess --> records
  records --> api[Service API] --> ui[Web UI]
  api --> cli[CLI and CI]
  neatlogs[Neatlogs] -. connector, later .-> events
  records -. connector, later .-> neatlogs
```

Every arrow carries `org_id` and `project_id`. Only the referee existed before; everything else is new.

**Who owns the record of a run (ARCH-002).** The event list of a run is the only source. The `RunLog` of that run is its only writer. Everything else, including the referee's `Run`, passports and assessments, is computed from events and can be computed again. Runs form a graph through `parent_run_id` and `delegation` events.

## 2. The two planes

| | Build | Production |
|---|---|---|
| Question | May this agent version be released? | Does the released version still behave like that? |
| Tools | Sandbox or test accounts, with faults | Real, never with faults: `Chain` refuses them |
| Mode | Observe or guard | Observe by default. Guard is opt-in and a human approves it |
| Requests and expected results | From the scenario | From the owner's ticket or queue, if they pass them on |
| Result | `Assessment` of the version, then a certificate or baseline | `Assessment` of the version in one window, against the certificate |
| Started by | CLI, CI or API | The agent's own process. Assessments run on a schedule |

**Build:** the owner declares tools, limits, faults and repeats -> ToolCert calls each tool through the chain -> the agent runs N times, with and without faults -> the referee checks each run -> receipts, stability and economics are computed -> `Assessment` -> PASS is signed as a certificate, WARN as a baseline, BLOCK is only a report.

**Production:** a run starts and opens a passport -> each call goes through the chain -> the run ends, effects are read back and the passport becomes final -> the sampling rule picks runs for receipts -> at the end of the window, drift, economics and the other claims give an `Assessment`. A run that never ends is closed after 24 hours without events, with outcome `failed` and what is missing named.

## 3. The way to a tool

```
agent -> recorder -> Shield -> faults -> tool
```

[`Chain`](../src/plotarmor/chain.py) fixes the order.

| Layer | Before the call goes on | When it comes back |
|---|---|---|
| Recorder | Stores `tool_call` | Stores `tool_result`: what the agent received, also after an error or a cancellation |
| Shield | Only for a write. Stores the claim, then `shield_decision`. It may answer or refuse a repeat, and then nothing below runs | Stores how the write ended |
| Faults | Build plane only. May skip the tool | May hide or change the result. Stores `fault_applied` before the agent sees the fault |
| Tool | The agent's own function, with its own arguments | |

- Every layer is one generator, which serves sync, async and parallel calls. `Chain.call` drives it for a sync tool, `Chain.acall` for an async one.
- A chain belongs to one run. The layers of a run share one `RunLog`, which numbers the events. The `ActionStore` is shared by all runs and processes.
- PlotArmor passes on the tool's own object and exception, in observe mode for every call. It never changes arguments, in any mode.
- PlotArmor sets no deadline of its own. The agent or its framework cancels a call, and a cancelled write counts as uncertain.
- A `tool_call` without a `tool_result` never ended. Nobody makes up a result for it.
- Two events can disagree on purpose. After `timeout_after_effect`, `tool_result` says timeout and `fault_applied` says that the tool ran once.
- An event that cannot be stored never stops a call. `run_ended.lost_events` counts it.

## 4. The Shield (IDEM-001, 002, 009, 010)

### Which write is it

The owner names two kinds of arguments for each write tool:

- `identity_fields` say which thing is acted on: the order. They make the action key, together with the organization, the project, the tool and the piece of work.
- `content_fields` must stay the same in a repeat: the amount. They are compared, and are not part of the key.

Everything else is ignored, because the agent can word it differently each time: notes, message texts and its own idempotency keys.

**For a refund, put the amount in `content_fields`, not in the identity.** A retry with another amount is then a conflict and is refused. In the identity it would be a new action and go through.

The piece of work is `RunContext.task_id`. Without one it is the first run of the delegation chain, and then a restart under a new run id is not recognized. The program that starts the agent sets it, for example to the ticket number. The same task started again after a crash, or handled by a sub-agent, is the same work. Another ticket may refund the same order again.

An action may happen as often as `RunContext.requests` ask for it, and once when nothing says so. Each permitted write is a **slot**. Two intended identical refunds are two slots, so both happen and a third does not.

### What a call may do

`ActionStore.claim` decides in one atomic step. The first row that applies wins.

| Slots of this action | Outcome | What the Shield does in guard mode |
|---|---|---|
| One is `failed`: it is known to have had no effect | RUN | Makes the write in that slot |
| One has the same content and is `uncertain`, or `claimed` and past its settle time | RESOLVE | Reads back first (below) |
| Fewer than allowed | RUN | Makes the write in a new slot |
| One has the same content and is `claimed` | WAIT | Asks again until that write ends or its settle time passes. Then it is one of the other rows |
| One has the same content and is `done` | REPLAY | Returns the stored result. If that is no longer stored or was not JSON, it refuses and says that the action was done |
| None of these | CONFLICT | Refuses: the same action with other content |

In observe mode the Shield makes the same decision, records it with `enforced: false`, and lets the call through. It does not wait, and it makes no extra read. Only a RUN changes the store. In both modes a write without a full identity is `unprotected`: it goes through and is recorded as such.

### Reading back

The Shield calls `read_back` before it claims. This one read serves two purposes. For a new write it gives `known_effect_ids`, the effects that were there before. For RESOLVE it is the check itself.

Take the effects that were found. Remove those in `known_effect_ids` of the uncertain attempt and those that another slot holds in `effect_id`. Of the rest:

| What is left | Meaning | Next |
|---|---|---|
| More effects with the same content than there are other slots that are claimed, uncertain or done without an `effect_id` | It happened | `finish(DONE, read_back)`, and return the effect's `result`. If it has none, refuse as done |
| Nothing at all, read at or after `settles_at_ms` | It did not happen | `retry`, then make the write. If `retry` returns None, ask `claim` again |
| Nothing at all, read earlier | Too early to say | Wait until `settles_at_ms` and read again |
| Anything else, such as an effect with other content (a partial write) | Unknown | Refuse as uncertain |

If the tool has no `read_back`, it raises, or `known_effect_ids` is None and something was found, the outcome stays unknown: refuse as uncertain. The Shield never repeats such a write.

### How a write ends

| The tool | State | Note |
|---|---|---|
| Returns a value that matches its output schema, or it has none | `done`, by response | The result is stored for a replay |
| Returns something else, such as an error text | `uncertain` | A strange answer is no proof of a write |
| Raises a code that `errors` marks `no_effect` | `failed` | A later call may run it |
| Raises anything else, times out or is cancelled | `uncertain` | The agent gets the error as it is. `settles_at_ms` is now + `settle_ms` |

Which writes need this: every tool that is not a `read`, also one whose side effect is `unknown`. Destructive and irreversible tools follow the same rules; the kinds differ in reports and in what an owner should choose for `on_shield_failure`.

At the claim, `settles_at_ms` is now + `timeout_ms` + `settle_ms`. **`timeout_ms` must be the longest time that the tool can still be writing.** If a tool writes later than that, a repeat is possible. ToolCert tests it.

### Every crash point

| PlotArmor or the agent stops | Stored | The same work, started again |
|---|---|---|
| Before the claim | nothing | A new write |
| Between the claim and the write | `claimed` | RESOLVE after the settle time: read-back finds nothing, so it runs once |
| During the write, or before `finish` | `claimed` | RESOLVE: read-back finds it and returns it, or finds nothing and runs it once |
| After `finish`, before the agent gets the answer | `done` | REPLAY |
| While resolving | `uncertain` or `claimed` | RESOLVE again. Two at once cannot both run: `retry` succeeds for one |
| In any of these, without a read-back | `claimed` | Refused as uncertain. A person decides |

A shared store uses its own clock: it takes the lengths of time from the attempt, not the caller's time of day.

### How long it is remembered

| What | Kept | Afterwards |
|---|---|---|
| The stored result of a `done` slot | 30 days, set per project | A repeat is refused as done, not run again |
| The slot itself: hashes, state, effect id | 400 days, and never less than the work can be started again | A repeat is new work |
| A `claimed` or `uncertain` slot | Until someone resolves it | It never expires by itself |

### When PlotArmor fails

| What fails | Guard mode |
|---|---|
| The action store, before the write | The tool's `on_shield_failure` applies: `refuse` (default) or `allow`. Recorded as `shield_failed` |
| The action store, after the write | The agent gets the tool's answer. The slot stays `claimed`, so a repeat is resolved by read-back |
| The read-back before a new write | The write goes on, with `known_effect_ids` None |
| Recording an event | The call goes on. The loss is counted |

In observe mode no failure of PlotArmor reaches the agent. A refusal is a `WriteRefused` whose code is the decision. Its message tells the agent what is known and not to try again.

## 5. Modules and lanes

One lane owns each directory. [tests/test_module_map.py](../tests/test_module_map.py) says what each may import, and fails when that is broken. All may import `contract`, `schema` and `interfaces`, except `reference` and `stats`, which stand alone.

| Directory in `src/plotarmor/` | Purpose | Public functions | Lane |
|---|---|---|---|
| `schema/`, `interfaces.py`, `chain.py` | Contracts and the chain | records, protocols, `Chain` | Foundation |
| `contract.py`, `engine.py`, `_*.py`, `fixtures/`, `server.py`, `ui/` | The referee, and the temporary page and samples | `check_run(run)` | Referee |
| `runtime/` | Wraps tools, starts and ends runs, recorder, `RunLog`, SQLite events, events to `Run` | `Armor`, `SqliteEventStore`, `to_run` | Runtime |
| `shield/` | The Shield layer, SQLite claims, receipts of actions | `Shield(store, log)`, `SqliteActionStore(path)` | Shield |
| `faults/` | The fault layer, one function for each fault | `FaultLayer(plan, log)` | Faults |
| `sandbox/` | Fake systems, one `ToolPack` per file | `PACKS` | Tool packs |
| `models/`, `reference/` | Model client with record and replay. The support agent | | Models |
| `agents/` | `AgentAdapter`s, and one run of an agent in a sandbox | `run_trial(...)` | Agents |
| `stats/` | Intervals, bootstrap, comparisons | | Statistics |
| `toolcert/` | Calls the tools and checks what they declare | `certify(tool)` | ToolCert |
| `chaosbench/`, `stability/` | Repeats runs with and without faults, and measures them | `run_chaos`, `run_stability` | Reliability |
| `receipts/`, `judge/` | Claims from the final message, matched to records. The model call | `check_message` | Receipts |
| `economics/` | Prices, cost groups, cost per success | `summarize` | Economics |
| `passport/` | Opens, finalizes and queries passports | `finalize(run_id)` | Production |
| `drift/`, `certificate/` | Drift. Assessment, signing, expiry, revocation | `compare`, `assess`, `sign`, `verify` | Certificate |
| `adapters/`, `ingest/` | Agent frameworks and MCP. Traces and logs from elsewhere | one module for each | Adapters |
| `storage/` | Postgres stores and migrations | implements the store protocols | Storage |
| `service/` | HTTP API, auth, scheduled work | `create_app` | Service |
| `client/` | Stores and calls over HTTP, for the Python SDK | `HttpActionStore`, `Client` | SDK |
| `cli/` (replaces `cli.py`) | Commands | `main(argv)` | CLI |
| `bench/` | Scenarios, runner, report. `bench/graders/` is independent | | Benchmark |

Outside: `web/` (UI lane), `sdk/typescript/` (SDK lane), `schemas/` (generated), `scenarios/` (Benchmark lane), `.github/` and `docs/operations/` (Operations lane).

### Turning events into the referee's `Run`

`to_run` builds a `Run` from events. **A run is judged together with its sub-agents**, because what was asked for is about the whole work. What is not on record stays missing, and is never filled in.

| Events | In the `Run` |
|---|---|
| Those of the first run and of all its sub-agents | One `Run`, named after the first. A sub-agent alone has `effects`, `usage` and `faults` None: it shows only a part of the work |
| The record is incomplete: a gap in `seq`, no `run_ended`, anything but `effects_read` after it, `lost_events` over 0, or a named sub-agent without events | `effects`, `usage` and `faults` are None |
| `run_started`, `tool_added` | `scope`, `agent`, `requests`, `tools`. A tool is left out, so that its checks are `not_assessed`, if two definitions share its name, its side effect is `unknown`, it has no `timeout_ms`, or an argument has no single type |
| Policy | `identity_fields` are the tool's identity and content fields together. The claim types and the cost limit are not events: the owner passes them to `to_run` |
| `tool_result` `ok`, `error`, `timeout` | The same status |
| `cancelled`, or an error that the tool marks as `unknown` | `timeout`, which means "outcome unknown", with its code |
| No result | `never_ended`, with the time that the call had lasted at least |
| `refused` | `error`, with the code of the refusal |
| An argument or result that is stored in part | Its whole fields. If a check needs a missing one, the tool loses its definition |
| `shield_decision` | A call that was answered takes the idempotency key of the call that made the write. If the tool has no key, both take the action key. With `ran_in_run`, `answered_from` is that call in the other run, whose events the caller passes as `earlier`. Without them, or if that run was other work, nothing shows who made the write, and the result is BLOCK. `extra_effect_ids` are passed on |
| `retry_of` missing | The nearest earlier call to the same tool that was not `ok` and did not run at the same time, with the same action key, or the same arguments |
| `effects_before` | Nothing. What was there before the run is no effect of it. It shows that an effect which appears later is new. If a `task_id` is set, an old effect may be of an earlier run of the task: then the tool counts as not read back, unless the new effects alone are more than was asked for |
| `effects_read` | `effects`, if the tool was not called again later. None if a tool that writes was called and not read. A tool with side effect `unknown` does not hide the others |
| `fault_applied` | `faults`. If the referee does not know the fault yet, `faults` is None |
| `model_usage` | `usage`, priced with the table that applied then. If any price is unknown, `usage` is None |

The `Finding` of the referee is about one run. A `Check` is the same thing for evidence from many runs or from a tool test, and refers to stored records with an `EvidenceRef`.

## 6. Who decides

| Decided by | What |
|---|---|
| A fixed rule | Action identity and every Shield decision, all referee checks, receipt labels, cost, drift, the verdict, access, expiry |
| Statistics, with the method and sample size shown | Stability and benchmark intervals. The limit it is held against is fixed beforehand |
| A model | Only which statements a message makes, when no rule can tell. Rules check its quotes and values, and match them to records. It never sets a label |
| A person | Limits, blocking, guard mode in production, revocation, an uncertain write without a read-back |

### Fail-closed behavior (ARCH-006)

| Invalid state | What happens |
|---|---|
| A record with an unknown key, a wrong type or a broken rule | It cannot be built or read. `ContractError` names the place |
| Evidence that is missing, or whose hash no longer matches | `not_assessed`, never a pass |
| Evidence that conflicts | `inconclusive` |
| A verdict that does not follow from its claims | `Assessment` refuses it |
| No baseline, or one that expired, was revoked or has a bad signature | `drift` is `not_assessed`, so the production result is BLOCK |
| The judge fails, is too slow or passes its budget | The whole message is unclassified text, so its claims stay unproven |
| No scope, or a record of another tenant | 404, the same as for a record that does not exist |

PlotArmor fails closed in what it **concludes**, and open in what it **does to an agent**, except for a guarded write with `on_shield_failure: refuse`.

## 7. Scope, identity and delegation

- **Tenant (ARCH-007).** Every record and every store method carries `org_id` and `project_id`. The service takes both from the API key and never from the request body. Every unique key in Postgres starts with both, and row-level security backs up the queries.
- **Agent version.** The owner names it. `AgentVersion` also has the model and the hashes of the prompt and configuration, so a change that kept its version is seen as drift.
- **Delegation (ARCH-008).** A sub-agent has its own run, with `parent_run_id`, `root_run_id` and the parent's `task_id`, `requests` and mode. The parent records `delegation`. The same write by parent and child is therefore one action. A child that is named but has no events makes the parent's record incomplete.
- **One writer.** A run is recorded by one process. Another process is another run with a parent.

## 8. Evidence, retention and redaction

- An `EvidenceRef` names a stored record, a path in it and the hash of the value there, with exact offsets for a quote.
- Redaction happens before storage. `ToolDef.redact` names fields, and the recorder also removes values under names such as `password`, `token` and `authorization`. The payload lists what was removed, and evidence that needs it is `not_assessed`. The stored tool result of an action is not redacted, because a replay must return it. It is kept for a shorter time and is never served by the API.
- Payloads over 256 KiB are not stored in the event, only their hash. The service may keep them in object storage under that hash.

| Data | Kept by default | Erasure |
|---|---|---|
| Events and payloads | 90 days. Those cited by a valid certificate stay until it expires | By run or by task: payload values are removed, while hashes and seq stay |
| Passports, receipts, assessments | 400 days | Quotes and identity values are removed. A result that can no longer be recomputed says so |
| Certificates, revocations, audit log | 7 years | They hold no message text or tool data |

## 9. Certificates

```
assessment PASS -> certificate (signed) -> valid -> expired
assessment WARN -> baseline (signed, "Not certified")  \-> revoked
```

- **Validity** is computed and never stored: the signature is good, now is before `expires_at_ms`, and there is no `Revocation`. A revocation is final. A new version needs a new assessment.
- **Expiry:** 90 days by default, at most 365.
- **Signing:** Ed25519 over the canonical JSON of the certificate. A key belongs to the service, or to the user for local use. Public keys are listed by `key_id`. When a key leaks it is withdrawn, and with it every certificate it signed, because a date can be forged. They are signed again from the stored assessments.
- **Verification** works offline, except for revocation. If that could not be checked, the answer is not "valid" and says why.

## 10. Service, storage and deployment

One container image runs in two roles: `api` and `worker`. Postgres is the only state, and object storage is optional. Agents talk to the API only.

| Where | Events | Action claims | Records |
|---|---|---|---|
| Local and CI | SQLite | SQLite | SQLite or files |
| Production, one host | SQLite, sent in batches | SQLite on that host | Service |
| Production, several hosts | The same | `HttpActionStore`: the service, with one row lock per action | Service |

SQLite runs in WAL mode. Events use `synchronous=NORMAL` and survive a crash of the process. Claims use `synchronous=FULL` and survive a loss of power as well. Events are sent at least once and stored once, by run and `seq`.

**API**, under `/v1`, JSON, cursor pages of at most 200. A key has scopes: `ingest`, `read`, `assess`, `admin`.

| Resource | Methods |
|---|---|
| `/runs/{id}/events` | POST a batch, GET |
| `/runs/{id}/passport`, `/passports` | GET, list |
| `/runs/{id}/result`, `/runs/{id}/receipts` | GET the `RunResult` and the claim receipts |
| `/actions:claim`, `/actions:retry`, `/actions:finish` | POST, one for each method of `ActionStore` |
| `/action-receipts` | GET, list |
| `/tools`, `/price-tables`, `/scenarios` | PUT, GET, list |
| `/toolcert-runs`, `/chaos-runs`, `/stability-runs`, `/receipt-runs` | POST events that a client has recorded, GET the checks. The service never runs a customer's agent or tools |
| `/assessments`, `/certificates` | POST, GET, list |
| `/certificates/{id}:verify`, `/certificates/{id}:revoke` | POST |
| `/drift-reports`, `/economics` | GET, list |
| `/runs/{id}` | DELETE: erasure |

**CLI:** `init`, `check`, `demo` (two refunds against one), `toolcert`, `chaos`, `stability`, `receipts`, `certify`, `verify`, `passport`, `drift`, `export`, `bench`, `serve`. Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when it could not be decided or the input is wrong.

### Overhead budgets (ARCH-011)

| What | Budget at p95 |
|---|---|
| A read or an observed call, local | 2 ms |
| A guarded write, local store, without the tool's read-back | 10 ms |
| The same with the service in the same region | 40 ms |
| Memory for each open run | 1 MB, plus payloads that are not sent yet |
| Unsent events | 10,000 or 64 MB. Beyond that they are counted as lost, and the agent goes on |

## 11. Threat model (SEC-001)

| Threat | Answer |
|---|---|
| A tool result or message tells PlotArmor what to conclude | Text is data. Rules decide, and the judge sees no tool records and has no tools |
| The agent makes up keys, amounts or requests | Identity comes from the owner's fields, requests from outside the agent |
| One tenant reads or blocks another | Scope from the key, scope in every key and query, row-level security, 404. Tested by SEC-011 and 012 |
| Someone forges or changes a certificate or evidence | Signatures, and hashes in every reference. Whoever controls the agent's process can still record false events: a certificate proves what was recorded |
| Secrets or personal data in payloads | Redaction before storage, short retention, erasure, no payloads in logs |
| Faults reach production | `Chain` refuses them, and nothing in a production context can carry a plan |
| The Shield is used to stop good work | Claims need the `ingest` scope of that project. Every refusal is recorded |
| A dependency is compromised | None in the core. Extras are pinned with hashes |

Out of scope: an attacker who already runs code in the agent's process.

## 12. Decisions

| Decision | Reason |
|---|---|
| Layers are generators | One Shield for sync and async tools. Two copies would drift apart, in the code that must not be wrong |
| After a timeout the agent sees the timeout, and the retry gets the confirmed result | Guard mode then changes only repeats. Nothing is hidden from the agent |
| For a refund, the order is the identity and the amount is content | The promise names both as identity. With the amount in the key, a retry with another amount would go through. The referee still compares both |
| New work needs a new `task_id`, not a time limit | A time limit would either block a real second refund or allow a late duplicate |
| Python dataclasses are the source of truth, and JSON Schema is generated | No extra dependency in the core, and one place to change (REPO-004) |
| FastAPI, psycopg 3 and plain SQL migrations | Small and well known. The records validate the input, so there are no second models |
| React with TypeScript, Vite and TanStack Router and Query | The same tools as the main Neatlogs app. The build is static files that the service hosts |
| `cryptography` for Ed25519 | The standard library has no signatures. It is an extra, and the browser can verify too |
| No ClickHouse (DATA-002) | Reads are by run, or by project and window, and windows are summed up when they close. At about 20 KB for each run, a million runs are 20 GB, which monthly Postgres partitions carry. Look again if PERF-009 misses its limits |
| No Redis (INFRA-006) | Claims need a durable transaction, and the queue is a Postgres table with `SKIP LOCKED` |
| Own service, not a part of Neatlogs (ARCH-012) | PlotArmor must work alone. Neatlogs already has trace storage, sandbox runs, repeats, release gates and pricing. Ours stay small and mean the same: a gate without evidence is incomplete, repeats belong to one case, and an unknown price stays unknown |

### What the Neatlogs connector needs

Read access to one project, chosen by its key. For each trace: a stable id that is unique within the project, the agent and its version, tool calls with arguments, results, errors and times, token counts, and the final message. A way to tell a clipped value from a whole one. To send results back: a place for a verdict with a link, and a key that makes a repeat harmless. Traces show neither requests nor effects, so imported runs have `not_assessed` checks until the owner supplies them.

### Repository (REPO-002 to 012)

| Topic | Decision |
|---|---|
| Location and boundaries | One repository, one Python package, with `web/` and `sdk/typescript/` beside it. No code is shared with other Neatlogs repositories |
| Versions of contracts | Each record has `name/vN`. Within a version only optional fields and new enum values may be added. An added field is left out while unused, so older hashes stay valid. Hashes and signatures use RFC 8785, and [schemas/README.md](../schemas/README.md) lists what only Python checks. Anything else is `vN+1`, and both are read for 12 months. Readers refuse unknown keys, so upgrade the service before the clients. [contract.md](contract.md) has the rules for `Finding` and `RunResult` |
| Fixtures | `tests/contracts/` for records, `scenarios/` for the benchmark, `examples/` for users. Synthetic only |
| Dependencies | None in the core. Extras: `sign`, `service`, `models` and one for each framework adapter. The lane that adds one owns its upgrades. Lock files are committed |
| Runtimes | Python 3.11 to 3.14, Node 22 and 24, Postgres 16 and later |
| License and visibility | Private, no license granted. Only the user can change that |
| Code ownership | The lane table above. One person owns the repository today, so a CODEOWNERS file would add nothing yet |
| Generated files | Only `schemas/`, committed. After a contract change run `python -m plotarmor.schema schemas`. A test fails when they are stale. Nobody edits them by hand |

[AGENTS.md](../AGENTS.md) has the working rules, and [benchmark.md](benchmark.md) the grading rules and gates.
