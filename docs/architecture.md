# PlotArmor architecture

PlotArmor sits between an agent and its tools. It records what happens as events, and computes every result from them. [product-promise.md](product-promise.md) says what it promises. This page says how it is built, which part does what, and why. Shapes are in code, and the code wins if the two differ: [`plotarmor.schema`](../src/plotarmor/schema/) holds the records, and [`plotarmor.interfaces`](../src/plotarmor/interfaces.py) what the lanes implement for each other.

## What works today, and what is planned

| Part | State |
|---|---|
| Wrapping tools, recording, observe and guard mode, on one machine | Works. [wrapping-tools.md](wrapping-tools.md), [shield.md](shield.md) |
| Guard mode for a system that shows only a number, and for a tool that only starts a job | Works, with the limits in [shield.md](shield.md#when-only-a-number-can-be-read). Not through the MCP proxy |
| Faults, ToolCert, ChaosBench, Stability, Receipts, Economics | Works. [faults.md](faults.md), [toolcert.md](toolcert.md), [chaosbench.md](chaosbench.md), [receipts.md](receipts.md), [economics.md](economics.md) |
| `plotarmor assess`: all of these in one verdict, with a signed certificate and web pages | Works, for tasks in the fake systems. [assess.md](assess.md) |
| `plotarmor verify` and `plotarmor drift`: a certificate, and production runs held against it | Works, for a directory and an event file on this machine. [certificates.md](certificates.md) |
| Assessing a production window with `assess_production`, and sampling runs for receipts | Python functions only. No command and no schedule runs them |
| Adapters for LangGraph, OpenAI Agents and Anthropic. Import of traces and logs | Works. [frameworks.md](frameworks.md), [importing.md](importing.md) |
| The TypeScript client in `sdk/typescript/` | It records only: Python reads the record and gives the verdict. No guard mode and no faults |
| A proxy in front of an MCP server | Works, over stdio. Not over HTTP. [mcp.md](mcp.md) |
| The service: one memory of writes and one store of runs for many machines, in Postgres, with a key for each project | Works, with a part of the API and without a worker. [service.md](service.md), [storage.md](storage.md) |
| Logs, trace spans and metrics of the service | Works. [observability.md](observability.md) |
| Assessments and certificates in the service, a worker for retention and schedules, erasure, a login for people | **Planned.** Sections 8 and 10 mark it |

"Planned" in this document means that there is no code for it on `main`.

## See the parts work

### Prerequisites

- Get a checkout with `git clone https://github.com/ankush-neatlogs/plotarmor`. No account is needed. Use macOS or Linux with [`uv`](https://docs.astral.sh/uv/). Python 3.11 or later works.
- Stay in the folder `plotarmor`. All commands start there.
- The example needs no key, account, network or model.

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

### One refund on its way through the layers

A fault loses the answer to the first refund, and the agent tries again. Save this as `try_layers.py`:

```python
from plotarmor.runtime import Armor

armor = Armor.local("refund-agent", mode="guard")
refunds = []  # stands for the payment system


def find_refunds(identity):
    return [r for r in refunds if r["order_id"] == identity["order_id"]]


@armor.tool(side_effect="irreversible", identity_fields="order_id", content_fields="amount",
            effect_id_field="refund_id", timeout_ms=1000, read_back=find_refunds)
def create_refund(order_id: str, amount: int) -> dict:
    refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id, "amount": amount})
    return refunds[-1]


asked = {"tool": "create_refund", "fields": {"order_id": "order-1", "amount": 50}}
with armor.run(requests=[asked], faults={"create_refund": "timeout_after_effect"}) as run:
    try:
        create_refund("order-1", 50)
    except TimeoutError:
        create_refund("order-1", 50)  # the agent tries again
    run.final("I refunded 50 for order-1.")

report = armor.check(run, says={"create_refund": "I refunded {amount} for {order_id}."})
for event in armor.read(run.id):
    body = event.body.to_dict()
    print(event.seq, body["kind"], body.get("decision") or body.get("fault") or body.get("status") or "")
print(len(refunds), "refund,", report.verdict)
```

```sh
.venv/bin/python try_layers.py
```

```text
1 run_started
2 effects_before
3 tool_call
4 shield_decision run
5 fault_applied timeout_after_effect
6 tool_result timeout
7 tool_call
8 shield_decision replay
9 tool_result ok
10 message
11 run_ended
12 effects_read
1 refund, WARN
```

| Events | What happened |
|---|---|
| 1, 2 | The run starts, and PlotArmor looks at what the payment system already holds |
| 3 to 6 | The recorder stores the call, and the Shield permits it. The tool makes the refund, the fault hides the answer, and the agent gets a timeout |
| 7 to 9 | The agent tries again. The Shield finds the refund and answers with it. The tool does not run, so there is no second fault |
| 10 to 12 | The final message, the end of the run, and what the payment system holds now |

`armor.check` computes the verdict from these events. It is WARN and not PASS when the actions are right but words or another risk remain open. The cost check does not apply when no cost limit is set. `print(report)` shows the reasons.

### When something is wrong

| What you see | Meaning | What to do |
|---|---|---|
| `2 refund, BLOCK` | Guard mode is off | Use `mode="guard"` |
| `decision` is `refuse_uncertain` | The Shield could not tell what became of the first write | [What each decision means](shield.md#what-each-decision-means) |
| BLOCK with lines marked `?` | Evidence is missing. That is never a pass | Follow the `->` lines of `print(report)` |
| `run_ended.lost_events` is over 0 | The event store failed. The agent went on, but the record has gaps | Repair the disk or the file, and run it again. Nothing can fill the gaps afterwards |
| `ContractError` | A record is broken or was changed | The message names the place. Restore the record. Never edit it |

[Section 6](#fail-closed-behavior-arch-006) has the rule behind each of these.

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
  records --> show["plotarmor show"] --> ui[Web UI]
  events -- EventSender --> api[Service API]
  claims -. "or HttpActionStore" .-> api
  api --> postgres[(Postgres)]
  neatlogs[Neatlogs] -. connector, planned .-> events
  records -. connector, planned .-> neatlogs
```

Every arrow carries `org_id` and `project_id`. The two connectors are planned. The claims of an agent are in a file on its machine, or at the service.

**Who owns the record of a run (ARCH-002).** The event list of a run is the only source. The `RunLog` of that run is its only writer. Everything else, including the referee's `Run`, passports and assessments, is computed from events and can be computed again. Runs form a graph through `parent_run_id` and `delegation` events.

## 2. The two planes

| | Build | Production |
|---|---|---|
| Question | May this agent version be released? | Does the released version still behave like that? |
| Tools | Sandbox or test accounts, with faults | Real, never with faults: `Chain` refuses them |
| Mode | Observe or guard | Observe by default. Guard is opt-in and a human approves it |
| Requests and expected results | From the scenario | From the owner's ticket or queue, if they pass them on |
| Result | `Assessment` of the version, then a certificate or baseline | `Assessment` of the version in one window, against the certificate |
| Started by | The command line or CI | The agent's own process. `plotarmor drift`, or your own program that calls `assess_production`. A schedule is planned |

**Build:** the owner declares tools, limits, faults and repeats -> ToolCert calls each tool through the recorder -> the agent runs N times, with and without faults -> the referee checks each run -> receipts, stability and economics are computed -> `Assessment` -> PASS is signed as a certificate, WARN as a baseline, BLOCK is only a report.

**Production:** a run starts and opens a passport -> each call goes through the chain -> the run ends, effects are read back and the passport becomes final -> the sampling rule picks runs for receipts -> at the end of the window, drift, economics and the other claims give an `Assessment`. A run that never ends is closed after 24 hours without events, with outcome `failed` and what is missing named. At the service, the passport becomes final when somebody asks for the run after its end. The later steps are taken by `plotarmor drift` or your own program, with the functions of `passport/`, `receipts/`, `drift/` and `certificate/`. No worker does it by itself.

## 3. The way to a tool

```
agent -> recorder -> Shield -> faults -> tool
```

[`Chain`](../src/plotarmor/chain.py) fixes the order.

| Layer | Before the call goes on | When it comes back |
|---|---|---|
| Recorder | Stores `tool_call` | Stores `tool_result`: what the agent received, also after an error or a cancellation |
| Shield | Only for a write. Stores the claim, then `shield_decision`. It may answer or refuse a repeat, and then nothing below runs | Stores how the write ended |
| Faults | Build plane only. May skip the tool | May hide or change the result. Stores `fault_applied` before the agent sees the fault, and only if it does. [faults.md](faults.md) has every fault |
| Tool | The agent's own function, with its own arguments | |

- Every layer is one generator, which serves sync, async and parallel calls. `Chain.call` drives it for a sync tool, `Chain.acall` for an async one.
- A chain belongs to one run. The layers of a run share one `RunLog`, which numbers the events. The `ActionStore` is shared by all runs and processes.
- PlotArmor passes on the tool's own object and exception, in observe mode for every call. It never changes arguments, in any mode.
- PlotArmor sets no deadline of its own. The agent or its framework cancels a call, and a cancelled write counts as uncertain.
- A `tool_call` without a `tool_result` never ended. Nobody makes up a result for it.
- Two events can disagree on purpose. After `timeout_after_effect`, `tool_result` says timeout and `fault_applied` says that the tool ran once.
- An event that cannot be stored never stops a call. `run_ended.lost_events` counts it.

## 4. The Shield (IDEM-001, 002, 009, 010)

[shield.md](shield.md) says how to set it up and what to do when it refuses. These are its rules.

### Which write is it

The owner names two kinds of arguments for each write tool:

- `identity_fields` say which thing is acted on: the order. They make the action key, together with the organization, the project, the tool and the piece of work.
- `content_fields` must stay the same in a repeat: the amount. They are compared, and are not part of the key.

Everything else is ignored, because the agent can word it differently each time: notes, message texts and its own idempotency keys.

**For a refund, put the amount in `content_fields`, not in the identity.** A retry with another amount is then a conflict and is refused. In the identity it would be a new action and go through.

The piece of work is `RunContext.task_id`. Without one it is the first run of the delegation chain, and then a restart under a new run id is not recognized. The program that starts the agent sets it, for example to the ticket number. The same task started again after a crash, or handled by a sub-agent, is the same work. Another ticket may refund the same order again.

An action may happen as often as `RunContext.requests` ask for it, and once when nothing says so. Each permitted write is a **slot**. Two intended identical refunds are two slots, so both happen and a third does not.

A request that names a content field covers only that content. If a ticket asks for 50 and for 30 on one order, each may happen once: a second 50 is a repeat and does not take the slot of the 30. If it asks for 50 twice and the agent tries again with 60, that is a conflict.

### Writes that need no protection

A tool with `idempotency: natural` has no second effect when it is repeated with the same arguments: it sets a status, writes a file or cancels an event. The Shield lets every call through and records `not_needed`. It claims nothing, reads nothing back and never answers with an old result. Open, closed and open again are three wanted writes, and the third must reach the tool. The owner answers for this declaration, and ToolCert tests it.

### What a call may do

`ActionStore.claim` decides in one atomic step. A slot is live unless it is `failed`. **A new write is permitted** if no slot is live, or if there are fewer live slots than `allowed`, and fewer with this content than the requests cover (`allowed_same`). So the first write of anything goes through: the Shield stops repeats, and the referee judges what was asked for. The first row that applies wins.

| Slots of this action | Outcome | What the Shield does in guard mode |
|---|---|---|
| A new write is permitted | RUN | Makes the write, in a `failed` slot if there is one, or else in a new one |
| One has the same content and is `uncertain` or `accepted`, or `claimed` and past its settle time | RESOLVE | Asks about its job, if it has one, and then reads back (below) |
| One has the same content and is `claimed` | WAIT | Asks again until that write ends or its settle time passes. Then it is one of the other rows |
| One has the same content and is `done` | REPLAY | Returns the stored result, and rather one that a read-back found, because the agent may not have seen it yet. If that is no longer stored or was not JSON, it refuses and says that the action was done |
| None of these | CONFLICT | Refuses: the same action with other content. If the earlier write is in doubt, it looks for it in the effects that it has just read, without waiting, so that the agent can be told |

**A free slot comes before a doubt.** Two refunds are wanted, the first is made, and its answer is lost. An agent that looks sees it and asks for the second one; another agent tries the first one again. The Shield cannot tell these calls apart, and it need not: one more refund is wanted in both cases, and there can never be more than two. If it resolved the doubt first, it would answer the careful agent with the refund that it has already seen, and the customer would get one. In exchange, a blind retry uses up a free slot. That is worse in one case: when somebody makes one of the two wanted refunds outside of PlotArmor and the requests still ask for both. A lost answer and a blind retry then make two more, and there are three in all.

In observe mode the Shield makes the same decision, records it with `enforced: false`, and lets the call through. It does not wait for another call, and it makes no extra read, so it records RESOLVE and WAIT as `refuse_uncertain`. Only a RUN changes the store. In both modes a write without a full identity is `unprotected`: it goes through and is recorded as such.

**Observe mode does wait for the claim store**, since the claim must be stored before the write. `Armor` ends each call to the store after `store_timeout` (2 seconds unless the owner sets it) and then goes on without it. There is normally one such call before the write and one after it, and one more if the claim took over a second. After a timeout, later calls do not wait until the store answers again. A `Shield` that is used without `Armor` waits as long as its store does: `SqliteActionStore` waits 5 seconds for a lock (`busy_seconds`).

A call has one `shield_decision`. There are more when a claim took too long and was made again, and then the last one counts. A call that was cancelled while it waited has none, and its tool did not run.

### Reading back

The Shield calls `read_back` before it claims. This one read serves two purposes. For a new write it gives `known_effect_ids`, the effects that were there before. For RESOLVE it is the check itself.

**`read_back` must read with the tenant's own access**, the same that the write uses. PlotArmor passes it only the identity, and cannot see whose data comes back. With wider access, an equal effect of another tenant could be taken for ours: the write would not be made, and the agent would get the other tenant's result.

The target system does not say which call made an effect, so all slots that write to the same thing count: with the same tool and identity, also those of other tickets. `Claim.others` holds them. An effect is **ours** if it has all identity and content fields, the same content, and a result that fits the output schema. A content field that the call left out may have any value.

Take the effects that were found. Remove those in `known_effect_ids` of the uncertain attempt and those that another slot holds in `effect_id`. Another slot with other content, which does not say what it made, explains one effect with that content: remove that one too. A **rival** is another slot with our content that may have made one of the rest and does not say which: it is claimed, uncertain, accepted, or done without an `effect_id`. One that was over before our attempt is not a rival, because `known_effect_ids` has what it made. The first row that applies wins.

| What is left | Meaning | Next |
|---|---|---|
| Nothing, and the tool had answered about something else | Unknown, however late | Refuse as uncertain. Only an effect or a person can settle it |
| Nothing, read at or after `settles_at_ms` | It did not happen | `retry`, then make the write. If `retry` returns None, ask `claim` again |
| Nothing, read earlier | Too early to say | Wait until `settles_at_ms` and start again |
| Nothing of ours, but something else, such as a partial write | Unknown | Refuse as uncertain |
| Ours, and a rival is still running | Too early to say: its answer will name its effect | Wait until it ends and start again |
| More of ours than there are rivals | It happened | `finish(DONE, read_back)`, and return the effect's `result`. If it has none, refuse as done |
| Ours, and this or an open rival is not past its settle time | Too early to say | Wait until all are and start again |
| Ours, no rival is `done`, and nothing else is left | One of these equal writes happened, and it does not matter which | As if this one happened. The others are then resolved without that effect, and made again if nothing is left for them. One whose tool answered about something else cannot be made again: if there are not more effects than such rivals, this is unknown. In its own action it is resolved first |
| Anything else | Unknown | Refuse as uncertain |

- If the tool has neither a `read_back` nor a total (below), the read-back raises, or `known_effect_ids` is None and something is left, the outcome stays unknown: refuse as uncertain. The Shield never repeats such a write.
- The same holds for a read-back that contradicts itself: it returns an effect of another identity, lists one `effect_id` twice, or gives an effect a `result` that names another id in `effect_id_field` or another identity. Then none of its effects count, and neither does an effect that is missing from it.
- The result that a read-back has just returned goes to the agent also if the store may not keep it, because of `redact` or its size. It is true and complete at that moment. The next repeat is refused as done.
- When a write is found and another equal one of this action is still in doubt, the Shield goes on to that one before it answers. If it was lost, this call makes it.
- "Start again" means a new read and then a new `claim`. A read that is newer than the claim can show the effect of a slot that the claim does not know. A read that is older than another slot's `read_back` finish is too old for the same reason.
- One effect never belongs to two slots. `finish` checks this in the same atomic step. If the answer of a tool names an effect that a read-back gave to another slot, the answer wins and the other slot is uncertain again. A tool without an `effect_id_field` cannot do that, so for such a tool the last row applies as long as a rival is `claimed`.
- **A system may start its ids again**, such as a fake one in memory after a restart. If an effect was not there at our first read, but another slot has its id and had ended before that read, the effect is a new one with an old id, and may be ours: refuse as uncertain. Real payment systems do not do this. In one rare case it refuses for no reason: the claim took over 1 second to reach the store, the process died right then, and an equal write of another ticket ended in that second.
- If effects are left that no slot explains, for example because a proxy below the Shield delivered one call twice, the Shield cannot undo them. The slot is finished with `extra_effect_ids`, and the decision says so.

### Reading a total (IDEM-019)

If the system lists no records, `ToolDef.total` names a number that the write moves, and the Shield reads it where it would call `read_back`. The claim keeps the number, whose it is (`of`), how far this write moves it, and the time of the store just before the reading started.

Two readings are compared: the one before the attempt, and the one of the call that has to decide. The second counts only if it began after the attempt had ended: after its answer or its error, or after its settle time if nothing came. A reading that was slow can be older than the write that it is held against, and then the Shield reads again.

**A total decides only if no other write can be in one of the two numbers and not in the other.** Another slot can, unless it is `failed`, or all that it did was in the first number: from its answer, or else its settle time, until the first reading began, more than `settle_ms` had passed. That is the longer one of both tools, because the reading can be so far behind, or the write takes so long to show. The same millisecond counts as not passed. The first row that applies wins:

| The case | Meaning |
|---|---|
| One of the two readings failed, was no number that JSON can hold exactly, or was of another `of`; or the write moves the number by nothing | Unknown: refuse as uncertain. Another reading never stands in for it |
| Another write can be in only one of the numbers | Unknown, and the text says so. It does not matter what the numbers are: a step does not say whose it is, and two can cancel each other |
| The second reading began before our attempt had ended | Too early to say |
| It moved by exactly our step | It happened: `finish(DONE, total)`. There is no result, so a repeat is refused as done |
| It moved in another way | Unknown |
| It did not move, and the tool had answered about something else | Unknown, however late |
| It did not move, and was read after our settle time | It did not happen: `retry`, then make the write |
| It did not move, and was read earlier | Too early to say |

Why this is right, if the owner's declaration is: both numbers hold all that others did before, and nothing that they did since. So the difference is what our write did. That is why our step counts as soon as a second reading shows it, and its absence only after our settle time.

- The owner's declaration is that nobody whom the store does not know moves the number from `settle_ms` before the first reading until the matter is decided, that `settle_ms` is long enough, and that `of` is right.
- Numbers are compared exactly, as the decimals that are written there. A system that adds in binary fractions gives 0.30000000000000004 for 0.1 and 0.2, and that is no step of 0.2.
- `Claim.others` has every slot of the project that was not over `settle_ms` before the first reading, with the same number, with a number that could not be read, or of the same tool without a total. A slot from a file of version 1 counts with every number.
- `Claim.others` is about the attempt of `Claim.record`. So a conflict says nothing about an earlier slot than that one.
- With many parallel writes on one number, most doubts stay doubts. That is the price of a rule that can be shown to be right.
- **It proves less than a record.** `confirmed_by: total` says so, the decision holds the number before and after, and an action receipt stays `uncertain`. Somebody whom PlotArmor does not know can move the number too: [shield.md](shield.md#when-only-a-number-can-be-read) says what that can cause.

### Asking about a job (IDEM-020)

With `ToolDef.job`, an answer that names a job proves only that the job has started. The slot is `accepted` and keeps the id and the answer. Its settle time has the `timeout_ms` of the job in it, also if the answer got lost.

After a `claim` that is not RUN, the Shield asks `job_status` about the jobs of this action, whatever their content. After a terminal status it reads again before the next claim. A job can finish during the status call.

| The status | The slot | Next |
|---|---|---|
| `failed` | `failed` | Claim again. The slot is free, also for other content |
| `succeeded` | `done`, confirmed by `job`, with the effect that the status names, or without one. Nobody guesses it | Claim again, and answer the repeat with the result of the status, or else with the answer that accepted the job |
| `running` | stays `accepted` | Nothing is to be found out about it, so look on as if it were `done`: another equal write may be in doubt, and this call may be for that one. If there is none, give the answer that accepted the job |
| `unknown`, or it fails | `uncertain`, so that `plotarmor settle` lists it. It is asked about again next time | The read-back or the total decides |

- One job is one write. The store marks a job id as shared across slots of the same tool in a project, even for different orders. A shared id proves nothing. The store rejects a status if the id became shared during the lookup.
- **A job need not name its effect.** So if either slot has a job or is still `claimed`, and there are not more effects of ours than rivals, the outcome is unknown: it could hear later that it succeeded, and then both would have the same effect.
- If the slot in doubt is not the one that `claim` named, a total says nothing about it: the job that is at work overlaps with it.
- If the store cannot keep what the system said, nothing runs, and the call is refused as `shield_failed`.
- `Job.wait_ms` limits the wait for status calls and pauses. A zero limit starts no pause but still allows one bounded status call for one second. The Shield ignores late answers. A synchronous lookup can continue on a worker thread. The limit does not interrupt the action store or the initial read.
- An action receipt is made from the record of the run, which has no status of the job. So it stays `uncertain`, unless the effects of the run were read.

### How a write ends

| The tool | State | Note |
|---|---|---|
| Returns a value that matches its output schema and has its `effect_id_field`, as far as it declares them | `done`, by response | The result is stored for a replay, without the fields in `redact`. A result with such a field is refused as done, not returned in part |
| Returns an object with an identity field that is not clearly that of the call | `uncertain` | Something was done, and nobody knows what. `settles_at_ms` gets `NEVER_MS` added: the time from which "not found" means "did not happen" never comes. It goes away when a person settles the write. [shield.md](shield.md#an-answer-about-something-else) says what is clearly the same |
| Has a `job`, and returns an answer with its id that matches the output schema | `accepted`, with the id and the answer | Without an id nobody knows whether a job was started: `uncertain` |
| Returns something else, such as an error text | `uncertain` | A strange answer is no proof of a write. A schema with a keyword that PlotArmor cannot check proves nothing either |
| Raises a code that `errors` marks `no_effect` | `failed` | A later call may run it |
| Raises anything else, times out or is cancelled | `uncertain` | The agent gets the error as it is. `settles_at_ms` becomes now + `settle_ms`, but never earlier than the claim said: the target system does not know that the agent gave up, and may go on until `timeout_ms` |

Which writes need this: every tool that is not a `read`, also one whose side effect is `unknown`. Destructive and irreversible tools follow the same rules; the kinds differ in reports and in what an owner should choose for `on_shield_failure`.

At the claim, `settles_at_ms` is now + `timeout_ms` + `settle_ms` + 2 seconds, and + the `timeout_ms` of a job. **`timeout_ms` must be the longest time that the tool can still be writing.** If a tool writes later than that, a repeat is possible. ToolCert tests it.

The 2 seconds are for the time from the claim to the start of the write. If the store or the log was so slow that less than 1 second of them is left, the Shield claims again before it writes.

### Every crash point

| PlotArmor or the agent stops | Stored | The same work, started again |
|---|---|---|
| Before the claim | nothing | A new write |
| Between the claim and the write | `claimed` | RESOLVE after the settle time: read-back finds nothing, so it runs once |
| During the write, or before `finish` | `claimed` | RESOLVE: read-back finds it and returns it, or finds nothing and runs it once |
| After `finish`, before the agent gets the answer | `done` | REPLAY |
| Any time after a job was accepted | `accepted` | RESOLVE: the system says what became of the job |
| While resolving | `uncertain` or `claimed` | RESOLVE again. Two at once cannot both run: `retry` succeeds for one |
| In any of these, with no read-back, total or job that can tell | `claimed` or `uncertain` | Refused as uncertain. A person decides |

**A person decides** with `settle(...)` or `plotarmor settle`, after looking in the target system. The slot becomes `done`, confirmed by `person`, or `failed`, and then the next call makes the write. Only a slot that is `uncertain`, or `claimed` and past its settle time, can be settled. `ActionRecord.settlements` keeps who said so, why and when, also when the slot is used again. [shield.md](shield.md#settling-a-write-in-doubt) shows how.

### Clocks

"Did not happen" rests on time: a write that is still running must not be taken for lost. So the time of day of an agent's machine is used for nothing. The Shield measures lengths of time on a steady clock. The store adds them to its own clock, and says in `Claim.now_ms` what that clock shows.

| What happens | What it can do |
|---|---|
| Two machines show a different time of day | Nothing. Only the clock of the store counts |
| The clock of the machine is set, forward or back | Nothing to `SqliteActionStore`. Its time follows the steady clock that all processes of the machine share, and is kept in the file |
| The machine sleeps, or is started again | The store counts too little time. A repeat waits longer, at most until the longest attempt is over |
| The clock of a shared database server jumps forward | A write that is running then can be taken for lost, and be made twice. Keep that clock slewed, not stepped |
| The file of the store is moved to another machine while a write is running | The same. Stop the agents first, and wait for the longest `timeout_ms` |
| A process stands still for more than 1 second after its last check, and just before the tool writes | If a repeat is resolved in that time, both write. Only a target system that accepts an idempotency key can stop this |

### How long it is remembered

**Today nothing is deleted,** neither from the file of `SqliteActionStore` nor at the service. The limits below are the design, and are planned.

| What | Kept | Afterwards |
|---|---|---|
| The stored result of a `done` slot | 30 days, set per project | A repeat is refused as done, not run again |
| The slot itself: hashes, state, effect id | 400 days, and never less than the work can be started again | A repeat is new work |
| A `claimed`, `uncertain` or `accepted` slot | Until someone resolves it | It never expires by itself |

### When PlotArmor fails

| What fails | Guard mode |
|---|---|
| The action store, before the write | The tool's `on_shield_failure` applies: `refuse` (default) or `allow`. Recorded as `shield_failed`. `allow` is only for a write that nothing is known about: if the store has already said that an earlier call may have made it, it is refused. A write that was let through has no slot, so a later repeat is a new write |
| The action store, after the write | The agent gets the tool's answer. The slot stays `claimed`, so a repeat is resolved by read-back |
| The read-back before a new write | The write goes on, with `known_effect_ids` None |
| The action store, after a read-back found the effect | The agent gets the effect's result. A later call finds it again |
| Recording an event | The call goes on. The loss is counted |

In observe mode no failure of PlotArmor reaches the agent. A refusal is a `WriteRefused` whose code is the decision.

**What the agent reads.** It repeats this to its customer, so the text says first what is known about the thing itself, and then that this call did not run and why. A write that is done is named with its effect id and its values. Any other effect that the last read showed for the same thing is named too, also one of another ticket: "nothing else was sent" stands there only if the target system has just shown nothing else. For one in doubt, the agent is told to say neither yes nor no. The values are those that the agents of this work have sent. A field in `redact`, a name that looks like a secret and a long text are left out, because the recorder stores what the agent receives. The recorded reason names no values at all.

### What the Shield does not do

- An equal effect that a person or another system made after the read before a write, or up to `settle_ms` before it, is taken for ours when that write is resolved. The customer then has one refund, which is the safe side. The same holds for a write by another tool, and for one that the Shield let through without a slot.
- The number of requests comes from the owner, not from the agent. If it is another one after a restart, the new one counts.
- A write without a full identity is not stopped. Guard mode stops repeats, and this one cannot be recognized as one. It is recorded as `unprotected`.
- `read_back` gets the identity in its normal form: text without spaces around it, 50 for 50.0. If the target system keeps `"order-1 "` as another order than `"order-1"`, the read-back must look for both.

## 5. Modules and lanes

One lane owns each directory. [tests/test_module_map.py](../tests/test_module_map.py) says what each may import, and fails when that is broken. All may import `contract`, `schema` and `interfaces`, except `reference` and `stats`, which stand alone.

| Directory in `src/plotarmor/` | Purpose | Public functions | Lane |
|---|---|---|---|
| `schema/`, `interfaces.py`, `chain.py` | Contracts and the chain | records, protocols, `Chain` | Foundation |
| `contract.py`, `engine.py`, `_*.py`, `fixtures/`, `server.py`, `ui/` | The referee, and the temporary page and samples | `check_run(run)` | Referee |
| `runtime/` | Wraps tools, starts and ends runs, recorder, `RunLog`, SQLite events, events to `Run` | `Armor`, `SqliteEventStore`, `to_run` | Runtime |
| `review.py`, `words.py` | The verdict on a run for a person, with reasons and next steps. One table of plain words for all checks, for every text that a person reads | `armor.check(run)`, `in_words(check, status, tool)` | Runtime |
| `decision.py`, `decision_review.py` | Bounded probability questions and their fixed-rule join. The model never protects a tool call | `GeminiDecision`, `RecordedDecision` | Runtime |
| `shield/` | The Shield layer, SQLite claims, receipts of actions | `Shield(store, log)`, `SqliteActionStore(path)` | Shield |
| `faults/` | The fault layer, and plans from a seed | `FaultLayer(plan, log)`, `build_plan(seed, tools)` | Faults |
| `sandbox/` | Fake systems, one `ToolPack` per file | `PACKS` | Tool packs |
| `models/`, `reference/` | Model client with record and replay. The support agent | | Models |
| `agents/` | `AgentAdapter`s, and one run of an agent in a sandbox | `run_trial(...)` | Agents |
| `stats/` | Intervals, comparisons over scenarios, gates, refusals | | Statistics |
| `toolcert/` | Calls the tools through the recorder of `runtime/` and checks what they declare | `certify(tool, ...)`, `assess(events)` | ToolCert |
| `chaosbench/`, `stability/` | Chooses the faults for a task, and judges runs with and without them | `chaosbench.fault_scenarios`, `chaosbench.report`, `stability.report` | Reliability |
| `receipts/`, `judge/` | Claims from the final message, matched to records. The model call | `check_message` | Receipts |
| `economics/` | Prices, cost groups, cost per success | `summarize` | Economics |
| `passport/` | Opens and finalizes passports | `open_passport(started)`, `finalize(events, run_id)` | Production |
| `drift/`, `certificate/` | Drift. Assessment, signing, expiry, revocation | `compare`, `assess_build`, `assess_production`, `sign`, `verify` | Certificate |
| `adapters/`, `ingest/` | Agent frameworks, and the MCP proxy. Traces and logs from elsewhere | one module for each framework, `python -m plotarmor.adapters.mcp`, `ingest.read` | Adapters |
| `storage/` | Postgres stores, keys and migrations | `PostgresActionStore`, `PostgresEventStore`, `PostgresRecordStore`, `migrate` | Storage |
| `service/` | HTTP API, keys in requests, limits, logs and metrics | `create_app`, `python -m plotarmor.service` | Service |
| `client/` | The action store and the sending of events over HTTP. Standard library only | `Client`, `HttpActionStore`, `EventSender` | SDK |
| `cli/`, `webapp/` | Commands, and the web pages that `plotarmor show` serves | `main(argv)` | CLI |
| `bench/` | Scenarios, runner, report. `bench/sandbox_tools.py` supplies ToolCert tests to the runner and CLI. `bench/trial.py` runs Receipts after read-back for `full` only. `bench/graders/` is independent | | Benchmark |
| `result_export.py` | Stable JSON exports for assessed and benchmarked runs | `validate`, `assess_results`, `benchmark_results` | Benchmark |

Outside: `web/` (UI lane), `sdk/typescript/` (SDK lane), `schemas/` (generated), `scenarios/` and `measurements/` (Benchmark lane), `compose.yaml` and `.github/` (Operations lane). `measurements/broad/` checks scenario pairs and reports stored trials. `measurements/google.py` gates the two direct Google experiment models. `measurements/reader/` stores optional receipt-reader answers by input hash for offline replay.

### Turning events into the referee's `Run`

`to_run` builds a `Run` from events. **A run is judged together with its sub-agents**, because what was asked for is about the whole work. What is not on record stays missing, and is never filled in.

| Events | In the `Run` |
|---|---|
| Those of the first run and of all its sub-agents | One `Run`, named after the first. A sub-agent alone has `effects`, `usage` and `faults` None: it shows only a part of the work |
| The record is incomplete: a gap in `seq`, no `run_ended`, anything but `effects_read` after it, `lost_events` over 0, or a named sub-agent without events | `effects`, `usage` and `faults` are None |
| `run_started`, `tool_added` | `scope`, `agent`, `requests`, `tools`. A tool is left out, so that its checks are `not_assessed`, if two definitions share its name, its side effect is `unknown`, or an argument has no single type. A missing `timeout_ms` costs only the timeout check |
| Policy | `identity_fields` are the tool's identity and content fields together. The claim types and the cost limit are not events: the owner passes them to `to_run` |
| `tool_result` `ok`, `error`, `timeout` | The same status |
| `cancelled`, or an error that the tool marks as `unknown`, or that it does not declare and `FAULT_ERRORS` has as `unknown` | `timeout`, which means "outcome unknown", with its code |
| No result | `never_ended`, with the time that the call had lasted at least |
| `refused` | `error`, with the code of the refusal |
| An argument or result that is stored in part | Its whole fields. If a check needs a missing one, the tool loses its definition |
| `shield_decision` | A call that was answered takes the idempotency key of the call that made the write. If the tool has no key, both take the action key. With `ran_in_run`, `answered_from` is that call in the other run, whose events the caller passes as `earlier`. Without them, or if that run was other work, nothing shows who made the write, and the result is BLOCK. `extra_effect_ids` are passed on |
| `retry_of` missing | The nearest earlier call to the same tool that was not `ok` and did not run at the same time, with the same action key, or the same arguments |
| `effects_before` | Nothing. What was there before the run is no effect of it. It shows that an effect which appears later is new. If a `task_id` is set, an old effect may be of an earlier run of the task: then the tool counts as not read back, unless the new effects alone are more than was asked for |
| `effects_read` | `effects`, if the tool was not called again later. `seen` names the last event of each run that was on record before the reading looked, and it covers the calls up to there only, whatever the clocks say. None if a tool that writes was called and not read. A tool with side effect `unknown` does not hide the others |
| `shield_decision`, in guard mode | `shield_ms` is the time until the last `run` was stored, or all of the call if the Shield answered or refused. A `run` also gives `action_key` |
| `fault_applied` | `faults`. If the referee does not know the fault yet, `faults` is None. The `effect_ids` of the event also say which call made an effect: the first one that the tool reported it to. A call with 0 `executions` made none |
| `run_ended` | `unfired_faults` stay in the events. The run did not test them |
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
| A request to the service without a good key | 401. A key without the scope for the address, or a write that names another project, gets 403 |
| A record of another tenant | 404, the same as for a record that does not exist |

PlotArmor fails closed in what it **concludes**, and open in what it **does to an agent**, except for a guarded write with `on_shield_failure: refuse`.

## 7. Scope, identity and delegation

- **Tenant (ARCH-007).** Every record and every store method carries `org_id` and `project_id`. In the service, both come from the API key and never from the request body. Every unique key in Postgres starts with both, and row-level security backs up the queries: the service connects as a role that cannot pass it, and refuses to start as a superuser. [storage.md](storage.md#tenants-sec-002-sec-011) has the details.
- **Who may do what.** A key of the service belongs to one project and has scopes. `ingest` is for agents: claim and finish writes, send events. `read` is for people and pages, and never shows the stored result of a write. `settle` is for one person: it says what became of a write in doubt, and nothing else. So an agent cannot settle its own doubt, and the name in a settlement is the label of the key. On one machine, whoever can write to the claims file can settle.
- **Agent version.** The owner names it. `AgentVersion` also has the model and the hashes of the prompt and configuration, so a change that kept its version is seen as drift.
- **Delegation (ARCH-008).** A sub-agent has its own run, with `parent_run_id`, `root_run_id` and the parent's `task_id`, `requests` and mode. The parent records `delegation`. The same write by parent and child is therefore one action. A child that is named but has no events makes the parent's record incomplete.
- **Order between runs.** Event numbers order one run. A recorded reading, a delegation and a recorded child end order different runs. Clocks never prove order, because different machines can have different clocks; unknown order makes dependent checks inconclusive.
- **One writer.** A run is recorded by one process. Another process is another run with a parent.

## 8. Evidence, retention and redaction

- An `EvidenceRef` names a stored record, a path in it and the hash of the value there, with exact offsets for a quote.
- Redaction happens before storage. `ToolDef.redact` names fields, and the recorder also removes values under names such as `db_password` and `authorization`, and bearer tokens in free text. An import follows the same rule. [Security](security.md) lists what is not recognized. The payload lists what was removed, and evidence that needs it is `not_assessed`. The stored result of an action is redacted too, but only by `ToolDef.redact`, not by names such as `token`: name every field there that must not be stored. A replay needs the whole result, so a repeat of such a write is refused as done instead of answered (section 4). The service gives the stored result only to a key with `ingest`, for the agent that repeats the write.
- Payloads over 256 KiB are not stored in the event, only their hash. Object storage for them is planned.

**Planned:** the limits and the erasure in this table. Today nothing is deleted for you, neither in your files nor at the service.

| Data | Kept by default | Erasure |
|---|---|---|
| Events and payloads | 90 days. Those cited by a valid certificate stay until it expires | By run or by task: payload values are removed, while hashes and `seq` stay |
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

**One machine needs no service.** Events and claims are in SQLite, `plotarmor assess` keeps its records as files in one directory, and `plotarmor show DIR` serves that directory to the web pages on `127.0.0.1`.

**The service is for several machines.** It is one process in front of Postgres 16, which holds all of its state. [service.md](service.md) starts it with Docker Compose and connects an agent. Agents talk to the API only. A second role, `worker`, is planned.

| Where | Events | Action claims | Records |
|---|---|---|---|
| Local and CI | SQLite | SQLite | Files |
| Production, one host | SQLite | SQLite on that host | Files, or the service |
| Production, several hosts | SQLite first, and `EventSender` sends them in batches in the background | `HttpActionStore`: the service, with one lock for each thing that is acted on | Passports, results and receipts at the service |

Events are in SQLite in WAL mode with `synchronous=NORMAL` and survive a crash of the process. Claims are in a file with a rollback journal and `synchronous=EXTRA`: slower, but they survive a loss of power, and a copy of the one file is complete. Events are sent at least once and stored once, by run and `seq`. If the service is down, they stay in the file.

**API**, under `/v1`, JSON, cursor pages of at most 200. A key has scopes: `ingest`, `read`, `settle`, `assess`, `admin`. Only `settle` can end a write in the name of a person. Nothing uses `assess` and `admin` yet.

| Resource | Methods | At the service | In `plotarmor show` |
|---|---|---|---|
| `/runs/{id}/events` | POST a batch, GET | Yes | GET |
| `/runs/{id}/passport`, `/passports` | GET, list | Yes | Yes |
| `/runs/{id}/result`, `/runs/{id}/receipts` | GET the `RunResult` and the claim receipts | Yes. It judges a run without the owner's prices and claim types, so never PASS | Yes |
| `/actions:claim`, `:retry`, `:finish`, `:find` | POST, one for each method of `ActionStore` | Yes | No |
| `/actions:now` | GET the clock of the store | Yes | No |
| `/action-receipts` | GET, list | Yes | Yes |
| `/key` | GET what the key may do | Yes | No |
| `/assessments`, `/certificates` | GET, list. POST is planned | Planned | Yes |
| `/certificates/{id}:verify` | POST | Planned | Yes |
| `/drift-reports` | GET, list | Planned | Yes |
| `/certificates/{id}:revoke`, `/economics`, `/tools`, `/price-tables`, `/scenarios` | | Planned | No |
| `/toolcert-runs`, `/chaos-runs`, `/stability-runs`, `/receipt-runs` | POST events that a client has recorded, GET the checks. The service never runs a customer's agent or tools | Planned | No |
| `/runs/{id}` | DELETE: erasure | Planned | No |

`plotarmor show` has no keys, because it serves this machine only. The service does not host the web pages.

**What the service tells about itself.** One JSON line for each request, and, if you name a collector of OpenTelemetry, trace spans and metrics. None of them hold what a client sent: a run is named by a part of the hash of its id. [observability.md](observability.md) has the fields.

**CLI:** `check`, `samples`, `demo` (two refunds against one), `bench`, `toolcert`, `settle`, `assess`, `chaosbench`, `stability`, `receipts`, `verify`, `drift`, `show` and `serve`. Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when it could not be decided or the input is wrong. `plotarmor COMMAND --help` has the options.

### Overhead budgets (ARCH-011)

**A guarded write does not meet its budget today.** On the laptop of [overhead.md](overhead.md#against-the-budget) it adds 34 to 58 ms, because each claim waits for the disk. The other local budgets are met. With the service on the same machine a guarded write took 10 to 21 ms at p95, within its budget. Over a real network it was not measured.

| What | Budget at p95 |
|---|---|
| A read or an observed call, local | 2 ms |
| A guarded write, local store, without the tool's read-back | 10 ms |
| The same with the service in the same region | 40 ms |
| Memory for each open run | 1 MB, plus payloads that are not sent yet |
| Events that wait for the service | They stay in the local file, which has no limit. The sender remembers 10,000 waiting runs, and counts the events of older ones as `lost`. Those are still in the file |

## 11. Threat model (SEC-001)

| Threat | Answer |
|---|---|
| A tool result or message tells PlotArmor what to conclude | Text is data. Rules decide, and the judge sees no tool records and has no tools |
| The agent makes up keys, amounts or requests | Identity comes from the owner's fields, requests from outside the agent |
| One tenant reads or blocks another | Scope from the API key, scope in every key and query, row-level security, 404. [A test](../tests/test_service_isolation.py) takes each level away and shows that the other one holds |
| An agent says that a person has settled its write | Only a key with the scope `settle` can, and it can do nothing else |
| Someone forges or changes a certificate or evidence | Signatures, and hashes in every reference. Whoever controls the agent's process can still record false events: a certificate proves what was recorded |
| Secrets or personal data in payloads | Redaction before storage, and no payloads, keys or run ids in the logs of the service. Planned: short retention and erasure |
| Faults reach production | `Chain` refuses them, and nothing in a production context can carry a plan |
| The Shield is used to stop good work | At the service, claims need the `ingest` scope of that project. Every refusal is recorded |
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
| React with TypeScript, Vite and TanStack Router and Query | The same tools as the main Neatlogs app. The build is static files, which `plotarmor show` serves. The service does not host them yet |
| `cryptography` for Ed25519 | The standard library has no signatures. It is an extra, and the browser can verify too |
| No ClickHouse (DATA-002) | Reads are by run, or by project and window, and windows are summed up when they close. At about 20 KB for each run, a million runs are 20 GB, which one Postgres table carries, and later monthly partitions. Look again if PERF-009 misses its limits |
| No Redis (INFRA-006) | Claims need a durable transaction. The queue of the planned worker is a Postgres table with `SKIP LOCKED` |
| Own service, not a part of Neatlogs (ARCH-012) | PlotArmor must work alone. Neatlogs already has trace storage, sandbox runs, repeats, release gates and pricing. Ours stay small and mean the same: a gate without evidence is incomplete, repeats belong to one case, and an unknown price stays unknown |

### What the Neatlogs connector needs

Read access to one project, chosen by its key. For each trace: a stable id that is unique within the project, the agent and its version, tool calls with arguments, results, errors and times, token counts, and the final message. A way to tell a clipped value from a whole one. To send results back: a place for a verdict with a link, and a key that makes a repeat harmless. Traces show neither requests nor effects, so imported runs have `not_assessed` checks until the owner supplies them.

### Repository (REPO-002 to 012)

| Topic | Decision |
|---|---|
| Location and boundaries | One repository, one Python package, with `web/` and `sdk/typescript/` beside it. No code is shared with other Neatlogs repositories |
| Versions of contracts | Each record has `name/vN`. Within a version only optional fields and new enum values may be added. An added field is left out while unused, so older hashes stay valid. Hashes and signatures use RFC 8785, and [schemas/README.md](../schemas/README.md) lists what only Python checks. Anything else is `vN+1`, and both are read for 12 months. Readers refuse unknown keys, so upgrade the service before the clients. [contract.md](contract.md) has the rules for `Finding` and `RunResult` |
| Fixtures | `tests/contracts/` for records, `scenarios/` for the benchmark, `examples/` for users. Synthetic only |
| Dependencies | None in the core. Extras: `sign`, `service`, `langgraph`, `openai-agents` and `anthropic`. The lane that adds one owns its upgrades. Lock files are committed |
| Runtimes | Python 3.11 to 3.14, Node 22 and 24, Postgres 16 and later |
| License and visibility | The repository is public since 29 December 2026. No license is granted yet, so nobody may copy or reuse the code. Only the user can change either |
| Code ownership | The lane table above. One person owns the repository today, so a CODEOWNERS file would add nothing yet |
| Generated files | Only `schemas/`, committed. After a contract change run `python -m plotarmor.schema schemas`. A test fails when they are stale. Nobody edits them by hand |
| Packaging check | `python3 scripts/check_cli_package.py` installs the local tree offline in a temporary environment and checks help, version and synthetic samples outside the checkout. The offline install needs the build dependencies in the uv cache. An empty cache fails |

[AGENTS.md](../AGENTS.md) has the working rules, and [benchmark.md](benchmark.md) the grading rules and gates.

## Owner

The Foundation lane owns this page. The lane in the table of [section 5](#5-modules-and-lanes) owns the row of its directory and says when it changes. The coordinator decides on a change to the contracts or to what one module may import from another. After such a change, this ends with `OK`:

```sh
.venv/bin/python -m unittest tests.test_module_map
```
