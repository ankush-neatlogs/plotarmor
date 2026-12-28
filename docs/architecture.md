# PlotArmor architecture

> First cut, for the runtime, fault, tool pack and Shield lanes. The rest follows on this branch.

[product-promise.md](product-promise.md) says what PlotArmor promises. This document says how it is built, who builds which part, and why. Shapes are in code: [`plotarmor.schema`](../src/plotarmor/schema/) holds the records and [`plotarmor.interfaces`](../src/plotarmor/interfaces.py) what the lanes implement for each other.

## 1. The way to a tool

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
- PlotArmor passes on the tool's own object and the tool's own exception. In observe mode this holds for every call. It never changes arguments, in any mode.
- PlotArmor sets no deadline of its own. The agent or its framework cancels a call, and a cancelled write counts as uncertain.
- A `tool_call` without a `tool_result` never ended. Nobody makes up a result for it.
- Two events can disagree on purpose. After `timeout_after_effect`, `tool_result` says timeout and `fault_applied` says that the tool ran once.
- An event that cannot be stored never stops a call. It is counted in `run_ended.lost_events`, and checks that need a complete record are then `not_assessed`.

## 2. The Shield

### Which write is it

The owner names two kinds of arguments for each write tool:

- `identity_fields` say which thing is acted on: the order. They make the action key, together with the organization, the project, the tool and the piece of work.
- `content_fields` must stay the same in a repeat: the amount. They are compared, and are not part of the key.

Everything else is ignored, because the agent can word it differently each time: notes, message texts and its own idempotency keys.

**For a refund, put the amount in `content_fields`, not in the identity.** A retry with another amount is then a conflict and is refused. In the identity it would be a new action and go through.

The piece of work is `RunContext.task_id`, or the run id without one. The program that starts the agent sets it, for example to the ticket number. The same task started again after a crash, or handled by a sub-agent, is the same work. Another ticket may refund the same order again.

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

In observe mode the Shield makes the same decision, records it with `enforced: false`, and lets the call through. It does not wait, and it makes no extra read. Only a RUN changes the store.

A write without a full identity is `unprotected`: it goes through and is recorded as such.

### Reading back

The Shield calls `read_back` before it claims. This one read serves two purposes. For a new write it gives `known_effect_ids`, the effects that were there before. For RESOLVE it is the check itself.

Take the effects that were found. Remove those in `known_effect_ids` of the uncertain attempt and those that another slot holds in `effect_id`. Of the rest:

| What is left | Meaning | Next |
|---|---|---|
| More effects with the same content than there are other slots that are claimed, uncertain or done without an `effect_id` | It happened | `finish(DONE, read_back)`, and return the effect's `result` |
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

### When PlotArmor fails

| What fails | Guard mode |
|---|---|
| The action store, before the write | The tool's `on_shield_failure` applies: `refuse` (default) or `allow`. Recorded as `shield_failed` |
| The action store, after the write | The agent gets the tool's answer. The slot stays `claimed`, so a repeat is resolved by read-back |
| The read-back before a new write | The write goes on, with `known_effect_ids` None |
| Recording an event | The call goes on. The loss is counted |

In observe mode no failure of PlotArmor reaches the agent.

A refusal is a `WriteRefused` whose code is the decision. Its message tells the agent what is known and not to try again.

## 3. Modules and lanes

One lane owns each directory. Every lane may import `schema`, `interfaces` and `contract`; the last column says what else.

| Directory in `src/plotarmor/` | Purpose | Public functions | Lane | May import |
|---|---|---|---|---|
| `schema/`, `interfaces.py`, `chain.py` | Contracts and the chain | records, protocols, `Chain` | Foundation | `contract` |
| `contract.py`, `engine.py`, `_*.py`, `fixtures/`, `server.py`, `ui/` | The referee, and the temporary page and samples | `check_run(run) -> RunResult` | Referee | |
| `runtime/` | Wraps tools, starts and ends runs, recorder, `RunLog`, SQLite `EventStore`, turns events into the referee's `Run` | `Armor`, `SqliteEventStore`, `to_run` | Runtime | `chain`, `shield`, `faults` |
| `shield/` | The Shield layer and the SQLite `ActionStore` | `Shield(store, log)`, `SqliteActionStore(path)` | Shield | |
| `faults/` | The fault layer, one function for each fault | `FaultLayer(plan, log)` | Faults | |
| `sandbox/` | Fake payments, email, tickets, database, search, calendar and files, each with a ledger that graders read | one pack per file, `PACKS` | Tool packs | |
| `models/` | Model client, record and replay | | Models | |
| `reference/` | The support agent. It knows nothing of PlotArmor | | Models | `models` |
| `stats/` | Statistics | | Statistics | nothing at all |

A lane does not import a directory that its row does not name. `reference/` and `sandbox/` never import `runtime` or `shield`: the program that starts the agent wraps the tools.
