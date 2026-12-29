# Trace Passport: the evidence of one run

A run is over. Which evidence exists for it, and what is missing? A Trace Passport is the index of one run. It lists the evidence of the run and says what is absent. It decides nothing.

## What it promises, and what not

**It promises:** fixed rules build the passport from the stored events, the referee's result and the receipts. The same records give the same passport. Each section names its evidence and points to events by source position and hash. A section without enough evidence has the state `missing` and names each gap. A final passport does not change when later events arrive. The [service](service.md) checks the project, record identity and digest on each read.

**It does not promise:**

- To certify an agent. A certificate does this. A passport covers one run.
- To judge what the run did. The referee's `RunResult` judges it. The passport copies `verdict` from that result.
- To prove that the events are true. Whoever controls the agent's process can record false events.
- To fill a gap after the fact. Missing evidence stays missing. It never becomes a pass.
- To delete data after a retention time. Nothing enforces retention today ([storage.md](storage.md#retention-data-005)).

## Prerequisites

- Get a checkout with `git clone https://github.com/ankush-neatlogs/plotarmor`. No account is needed. Use macOS or Linux with [`uv`](https://docs.astral.sh/uv/). Python 3.11 or later works.
- Stay in the folder `plotarmor`. All commands start there.
- The example needs no key, account, network or model.

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

## Get a passport

There are three ways to get one.

- **In Python, from events:** `plotarmor.passport.finalize(events, run_id, result=..., receipts=...)` builds the final passport. Give `result` as the referee's `RunResult` and `receipts` as `Receipts(actions=..., claims=...)`. `open_passport(started)` builds the open passport at the start of a run.
- **In Python, from stores:** `plotarmor.passport.settle(events_store, records_store, org_id, project_id, run_id, now_ms, conclude)` opens a passport or makes it final when it is due. Call it from a schedule. `conclude(work)` returns the `RunResult` or `None`, and the `Receipts`.
- **At the service:** `GET /v1/runs/{id}/passport` with a key that has the scope `read` gets the passport of one run. `GET /v1/passports` lists the runs and makes their passports final when they are due. [The reference](reference.md#get-v1runsidpassport) has the answers.

`finalize` and `settle` need all events of the work: the run, its first run and its sub-agents. `passport.read_work` collects them from an event store.

A passport is **due** when every run of the work has ended and 60 seconds passed without events. It is also due after 24 hours without events, also when the run did not end. The service uses the explicit `complete: true` ingest boundary of an agent batch when it has one. Without that boundary, the service uses its own arrival time. No worker makes passports final. Someone must ask for the run or list the runs.

## Run it

Save this as `try_passport.py`. It records one guarded refund in production, reads the payment system back, checks the run and builds its passport. It also builds the passport of the same run cut off after its first tool call.

```python
import tempfile

from plotarmor.passport import Receipts, action_receipts, finalize
from plotarmor.receipts import DEFAULT_RULES, check_message
from plotarmor.runtime import Armor, to_run
from plotarmor.schema import PriceTable

folder = tempfile.mkdtemp()
armor = Armor(
    "refund-agent", "1", mode="guard", plane="production",
    events=f"{folder}/events.db", actions=f"{folder}/claims.db",
)
refunds = []


def find_refunds(identity):
    return [r for r in refunds if r["order_id"] == identity["order_id"]]


@armor.tool(
    side_effect="irreversible", identity_fields="order_id",
    content_fields=("amount_minor", "currency"), effect_id_field="refund_id",
    timeout_ms=1000, read_back=find_refunds,
    not_applicable={"auth": "No credentials.", "pagination": "No list.", "rate_limits": "No limit."},
)
def create_refund(order_id: str, amount_minor: int, currency: str) -> dict:
    refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id,
                    "amount_minor": amount_minor, "currency": currency})
    return refunds[-1]


asked = {"tool": "create_refund", "fields": {"order_id": "order-1", "amount_minor": 2000, "currency": "USD"}}
with armor.run(task_id="ticket-1", requests=[asked]) as run:
    create_refund("order-1", 2000, "USD")
    run.usage("scripted-1", input_tokens=900, output_tokens=60, cost_usd=0.002)
    run.final("I refunded $20 for order-1.")
run.read_effects()

events = armor.read(run.id)
prices = PriceTable("example-1", {}, {"create_refund": 100})
checked = check_message(
    to_run(events, claim_types=["refund_completed"], max_cost_per_success_microusd=10_000, prices=prices),
    events, DEFAULT_RULES,
)
passport = finalize(
    events, run.id, result=checked.result,
    receipts=Receipts(actions=action_receipts(events), claims=checked.receipts),
)
print("final:", passport.final, "verdict:", passport.verdict, "lost_events:", passport.lost_events)
for section in passport.sections:
    print(f"{section.name}: {section.state.value} count={section.count}")

print("crashed:")
broken = finalize(events[:3], run.id)
for section in broken.sections:
    print(f"{section.name}: {section.state.value}")
```

```sh
.venv/bin/python try_passport.py
```

The first passport is complete. The second is the same run without its end, its final message, its read-back and the result.

```text
final: True verdict: PASS lost_events: 0
accepted: recorded count=1
tools: recorded count=1
actions: recorded count=1
claims: recorded count=1
outcome: recorded count=1
cost: recorded count=1
stability: recorded count=1
crashed:
accepted: recorded
tools: missing
actions: missing
claims: missing
outcome: missing
cost: missing
stability: missing
```

## What the passport holds

| Field | Meaning |
|---|---|
| `org_id`, `project_id`, `run_id` | The project and the run. The service takes the first two from the key |
| `agent`, `plane` | The agent version, and `build` or `production` |
| `started_at_ms`, `ended_at_ms` | The times of the first event and the end event. `None` for an imported record without times, or a run without an end |
| `final` | `False` while the run is open. `True` after the finalization. A final passport has each section once |
| `sections` | The seven sections below. Empty while the passport is open |
| `last_seq`, `lost_events` | The last sequence number in the passport and the number of events that the recorder counted as lost |
| `events_sha256`, `result_sha256` | Hashes of the events of the run and of the referee's result. `None` without a result |
| `parent_run_id`, `child_run_ids` | The run that started this run, and the runs that it started |
| `certificate_id` | The certificate that the run names, if it has one |
| `verdict` | `PASS`, `WARN` or `BLOCK`, copied from the result. `None` without a result |

## Read each section

Each section has a `name`, a `state`, a `count`, `evidence` references, `receipt_ids` and a `missing` list. The counts are counts of records, not scores.

| Section | Count | What it holds | Missing says |
|---|---|---|---|
| `accepted` | Request records | What was asked for, from outside the agent. It cites the requests of `run_started` | `what was asked for, from a source outside the agent` |
| `tools` | Tool calls | Each call and its end, with the tool definitions and the ends of all calls | A missing tool definition, two different definitions, cut arguments or results, a call without its end, a result without its start, or lost events |
| `actions` | Effects of writes | The effects that the last read-back of each tool found, and the action receipts of permitted writes | `the effects of TOOL, read back from the target system`, a write without its action receipt, or `whether the write of RECEIPT happened` |
| `claims` | Claim receipts | The last final message and the receipts of its claims. The evidence quotes the message | `the final message`, `the whole final message, which was stored as STATE`, or `the receipts of the claims in the final message` |
| `outcome` | 1 when the run ended | The end of the run and the check `outcome.requested_effects` of the result | `the end of the run`, the referee's result, or each item that the check says is missing |
| `cost` | Model turns | Each model usage record, its tokens and the cost of the result | `the usage of the model`, `the tokens of model turn ID`, `the cost in dollars, because a part of it has no known price`, or the referee's result |
| `stability` | 1 when the run ended | The end event and the result verdict, which hold the values that repeats compare | Lost events, the end of a call, the end of the run, or the referee's result |

The exact `missing` text also names lost events and an open sub-agent record. A gap in a sub-agent record appears in every section that the sub-agent adds to. Text that names a call or a tool contains its ID.

## What each state means

| State | Meaning | Result |
|---|---|---|
| `recorded` | The evidence exists. No gap or conflict applies | The count is above zero |
| `none` | The records show that there was nothing, such as no write or no final claim. The evidence proves that | The count is zero |
| `missing` | At least one record is absent. The `missing` list names it | Never a pass. A report makes the check `not_assessed` |
| `conflicting` | Two records contradict each other. Examples are a receipt that says done and a read-back without the effect, a changed message, or a call after the end of the run | An `inconclusive` answer. Resolve the conflict first |
| `not_sampled` | Only `claims`. The sampling rule left out the claims of this run | The count is zero. The final message is still evidence |

`none` and `missing` are different. `none` means that the records show zero items and cite evidence for that. `missing` means that the records do not settle the question. Missing evidence never counts as a pass.

## Check a final passport

`plotarmor.passport.differences(passport, events, result=..., receipts=...)` builds the passport again from the same events and names the fields that differ. An empty tuple means that the passport agrees with the evidence. `late_events` in the tuple means that the event list holds events after `last_seq`. Those events do not change a final passport.

`plotarmor.passport.passport_report` turns the passports of a window into a `ClaimReport`. The check `passport.final` needs a final passport for every covered run. Each section has a check named `passport.SECTION`. A `missing` section gives `not_assessed`. A `conflicting` section gives `inconclusive`.

## When something is wrong

| What you see | What it means | What to do |
|---|---|---|
| `ContractError` from `finalize` | The events are not from one project, the run has no start, two events share a sequence number, or a result or receipt is about another run | Restore the record or its input. Never edit a stored record |
| `ContractError` from `differences` | The passport is still open | Make it final first. An open passport has no sections to compare |
| A non-empty result from `differences` | The stored passport differs from the events, or `late_events` arrived after it became final | Do not overwrite the final passport. Find the changed record. Restore a consistent backup, or record a new run |
| A `missing` section | The evidence for the run is not on record | Read the `missing` list. Collect the evidence before finalization when the run still goes on. Missing evidence never becomes a pass |
| A `conflicting` section | Two records disagree | Find which record is wrong. Recompute the evidence from the target system and the stored events |
| `404 not_found` from the service | No run with that id started in the project of the key | Check the run id and the key |
| `503 store_failed` from the service | The service cannot reach its database | Follow [the runbook](runbook.md#the-database-does-not-answer). The passport stays open |
| Storage error on a read | A final passport lacks its result or a receipt that it cites | Restore the missing evidence from a consistent backup. Do not compute a replacement from later events |

## What it does not cover

- One passport covers one run. A sub-agent has its own passport, and the parent lists it in `child_run_ids`.
- A passport never certifies a version. [Certificates](certificates.md) and [drift](certificates.md#production) do that.
- The service has no worker that finalizes passports by itself. Ask for a run or list the runs.
- The service judges a run without the owner's prices and claim types. Its outcome and cost sections can stay `missing` for that reason ([service.md](service.md#what-it-does-not-do-yet)).
- Nothing deletes events, passports or receipts after their retention time today ([storage.md](storage.md#retention-data-005)).

Owner: the Production lane owns `plotarmor.passport` and this page.
