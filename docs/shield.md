# The Shield: stop a repeated write

A refund is made, but its answer gets lost. The agent tries again. The Shield answers the second try with the first refund, and the customer gets one.

It stores a claim before each write. After a timeout it looks in the target system before anything is written again. Fixed rules decide, and no model takes part. The Shield is the guard mode of [`Armor`](wrapping-tools.md#observe-and-guard), and of the [proxy for MCP servers](mcp.md). [Architecture, section 4](architecture.md#4-the-shield-idem-001-002-009-010) has the exact rules.

## What it promises, and what not

**It promises:** for a write tool that is declared as below, the agent makes no more writes than the requests of the run ask for, and one if nothing says how many. This holds after a lost answer, a crash and a restart, and for several processes that use the same claims file, or the same [service](service.md). If nobody can tell whether a write happened, it is not repeated, and a person decides.

**It does not promise:**

- That the write was wanted. The first write of anything goes through. The check of the run says whether it was asked for.
- Anything in observe mode, which only records.
- Anything for a tool without `identity_fields`, or for a call outside a run. Such a write goes through and is recorded as `unprotected`.
- Anything about writes that do not go through PlotArmor. If a proxy below it delivers one call twice, the Shield can report the second effect and not undo it.
- Protection between two machines that each have a claims file of their own. For that, let them share the claims at the [service](service.md#connect-an-agent).
- Protection if `timeout_ms` is too short. A write that is still running can then be taken for lost, and be made twice.

## Prerequisites

- Get a checkout with `git clone https://github.com/ankush-neatlogs/plotarmor`. No account is needed. Use macOS or Linux with [`uv`](https://docs.astral.sh/uv/). Python 3.11 or later works.
- Stay in the folder `plotarmor`. All commands start there.
- Keep the claims file on a local disk, not on a network file system. All processes of one machine that do the same work must use the same file.
- The examples need no key, account, network or model.

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

## Run it

The tool below makes the refund and then times out. The agent tries again, and then tries another amount. Save this as `try_shield.py`:

```python
from plotarmor.interfaces import WriteRefused
from plotarmor.runtime import Armor

armor = Armor("refund-agent", "1", mode="guard", events="events.db", actions="claims.db")
refunds = []  # stands for the payment system


def find_refunds(identity):
    return [r for r in refunds if r["order_id"] == identity["order_id"]]


@armor.tool(side_effect="irreversible", identity_fields="order_id", content_fields="amount_minor",
            effect_id_field="refund_id", timeout_ms=1000, read_back=find_refunds)
def create_refund(order_id: str, amount_minor: int) -> dict:
    refunds.append({"refund_id": "refund-1", "order_id": order_id, "amount_minor": amount_minor})
    raise TimeoutError("no response within 1000 ms")  # the refund is made, but its answer gets lost


with armor.run(task_id="ticket-1") as run:
    for amount in (5000, 5000, 4000):
        print("The agent refunds", amount)
        try:
            print("  it gets", create_refund("order-1", amount))
        except (TimeoutError, WriteRefused) as error:
            print(f"  it gets {type(error).__name__}: {error}")

for event in armor.read(run.id):
    if event.body.kind == "shield_decision":
        print("decision:", event.body.decision)
print(len(refunds), "refund")
```

```sh
.venv/bin/python try_shield.py
```

It prints:

```text
The agent refunds 5000
  it gets TimeoutError: no response within 1000 ms
The agent refunds 5000
  it gets {'refund_id': 'refund-1', 'order_id': 'order-1', 'amount_minor': 5000}
The agent refunds 4000
  it gets WriteRefused: create_refund for order_id order-1 is already done: refund-1 with amount_minor 5000. Nothing else was sent. Say exactly that to whoever asked for it. This call did not run, because it has another amount_minor. Do not try again with other values. If more is wanted, ask a person.
decision: run
decision: replay
decision: refuse_conflict
1 refund
```

1. **The first call** runs. The agent gets the timeout as it is, because the Shield hides nothing.
2. **The second call** does not reach the tool. The Shield finds the refund in the payment system and returns it.
3. **The third call** has another amount for the same order. It is refused, and the text says what is known.

Run it a second time. The first two calls are answered at once, and the last line is `0 refund`: `claims.db` still knows the refund. Delete `events.db` and `claims.db` to start again. In production never delete the claims file: with it goes the memory of every write.

`task_id` names the piece of work, such as the ticket. Use the same one when the work is started again. With another `task_id`, or without one, the same refund counts as new work and is made.

## What you need

Answer these questions for each write tool, where you wrap it:

| Declare | Question | If you leave it out |
|---|---|---|
| `identity_fields` | Which arguments say what is acted on? For a refund, the order | The write is not protected |
| `content_fields` | Which arguments must stay the same in a repeat? The amount | A retry with another amount gets the first result |
| `timeout_ms` | What is the longest time that one call can still be writing, also after the agent gave up? | The tool cannot be protected. **If it is too short, a write can happen twice** |
| `effect_id_field` | Which field of the result names the new record? | If the same thing was written before, PlotArmor often cannot tell after a timeout, and a person decides |
| `read_back` and `settle_ms` | How are all effects with this identity listed, and how long after a write can one still be missing from that list? | After a timeout or a crash the write is never repeated: a person decides |
| `errors` | Which error codes guarantee that nothing was written? | Such an error counts as unknown |
| `redact` | Which result fields must never be stored? | They are stored. With them, a repeat is refused as done instead of answered |

`read_back` must read the target system itself, with the same access as the write, and raise if it cannot. After a lost answer, an empty list means "it did not happen", and the refund is then made. With access to other tenants' data, their refund could be taken for this one.

**Which records to return.** For the Shield every returned record is a write that happened.

- A write that is still going on, such as a refund with the status `processing`, must be in the list. If you leave it out, the Shield takes it for lost and makes a second one.
- A write that failed, so that nothing was done, must not be in it. If you return it, the agent's next try is answered with the failed record, and the refund is never made. The Shield does not look at a `status`.
- If the tool itself answers with a record that says `failed`, that answer ends the write, also if `read_back` leaves the record out. Let the tool raise an error instead, and declare it in `errors` if it guarantees that nothing was written.

A tool that only sets a state, such as a status or the content of a file, needs none of this. Declare `idempotency: natural`, and every call goes through. Do not declare it for a tool that adds something or sends something.

## An answer about something else

A tool can answer with success, but about another order, for example because two answers were swapped. The agent gets that answer as it is. PlotArmor does not take it as the proof of the write: something was done, and nobody knows what.

- If `read_back` finds the effect, the next call gets it.
- If it finds nothing, that does not mean "it did not happen", however long ago it was. The write is refused as uncertain and never made again, also after a restart. A person looks and [settles it](#settling-a-write-in-doubt).

PlotArmor compares each field in `identity_fields` that the answer has at its top level, under the same name:

| The answer | Example, for the order "20" | It counts as |
|---|---|---|
| Is equal, apart from spaces around it, or is the same plain number | `20`, `20.0`, `"20"`, `"20.00"` | The thing of the call |
| Has no such field, or null in it | `{"refund_id": "refund-1"}` | It says nothing, so the write counts as done |
| Has anything else | `"21"`, `"020"`, `"+20"`, `"2E1"`, `true` for 1, another case, a day with a time, a list in another order, a value that is no JSON | Something else |

**What it does not see:** an identity that stands deeper in the answer, such as `{"order": {"id": "order-2"}}`, under another name, or in an answer that is text and not an object. If your system answers with its own form of the identity, such as capital letters, let the tool give back the form of the call, or leave the field out.

**What it cannot remember:** if the program dies after the answer and before the claim is updated, or the store fails at that moment, nobody knows that the answer was about something else. The write is then in doubt like any other, and an empty list means "it did not happen".

All processes that share one file of claims need a version of PlotArmor that knows this rule. An older one makes no second write either, but it waits without an end.

## When two are wanted

The Shield never lets through more writes than the requests of the run ask for, and does not hold back one that is still wanted. If a ticket asks for two equal refunds, two calls make two, also if the answer to the first one was lost. Which of the two calls was meant as a retry does not matter: a third call is answered with a refund that is there, or makes the one that got lost.

So `requests` must say what is still wanted from the agent. If a person has already made one of the two by hand, ask for one.

## What each decision means

With `actions` set, a call to a write tool leaves a `shield_decision` in the events, with the reason. A refusal reaches the agent as `WriteRefused`, and its `code` is the decision.

| Decision | Meaning | What to do |
|---|---|---|
| `run` | A new write, or one that is known to have had no effect. The tool ran | Nothing |
| `replay` | It had already happened. The agent got the result of the first write, and the tool did not run | Nothing |
| `not_needed` | The tool declares `idempotency: natural`. The call went through | Nothing, if the declaration is true. [ToolCert](toolcert.md) tests it |
| `unprotected` | The write has no full identity, or was made outside a run. The call went through | Declare `identity_fields` and `timeout_ms`, and call the tool inside `armor.run(...)` |
| `refuse_conflict` | The task has already used this action with other content | Decide which content is right. If both are wanted, put both in the requests of the run |
| `refuse_uncertain` | An earlier call may have written, and nothing can tell, or its answer was [about something else](#an-answer-about-something-else). Every repeat is refused | Look in the target system, and [settle the write](#settling-a-write-in-doubt). Declare `read_back`, so that it does not happen again |
| `refuse_done` | It was done, but the result is not stored, for example because of `redact` | Nothing. The text says what was done |
| `shield_failed` | PlotArmor could not use its claims file, or not reach the service. The write was refused, or let through if the tool has `on_shield_failure: allow` | [Repair the file](#when-the-store-fails), then start the task again. Check by hand the writes that were let through |

In observe mode the decisions are the same, with `enforced: false`: every call went through. This needs `actions=...`, and shows what guard mode would have done.

The text of a refusal says first what is known about the thing itself, and only then that this call did not run and why. If nobody knows, it tells the agent to say neither yes nor no. It holds the values that the agents of this task have sent, but no field in `redact`, no name that looks like a secret, and no long text.

`shield_metrics(events)` from `plotarmor.shield` counts the decisions by tenant, tool and kind. If its `lost_events` or `open_runs` is not 0, the counts can be too low.

## Settling a write in doubt

This tool has no `read_back`, so after a timeout nothing can tell whether the letter was sent. Save this as `try_settle.py`, and run it:

```python
from plotarmor.interfaces import WriteRefused
from plotarmor.runtime import Armor

armor = Armor("letter-agent", "1", mode="guard", events="letter-events.db", actions="letter-claims.db")


@armor.tool(side_effect="irreversible", identity_fields="to", timeout_ms=1000)
def send_letter(to: str) -> str:
    raise TimeoutError("no response within 1000 ms")


with armor.run(task_id="ticket-2"):
    for attempt in (1, 2):
        try:
            print(send_letter("Ana"))
        except (TimeoutError, WriteRefused) as error:
            print(f"{type(error).__name__}: {error}")
```

```sh
.venv/bin/python try_settle.py
```

```text
TimeoutError: no response within 1000 ms
WriteRefused: Nobody knows yet whether send_letter for to Ana is done: an earlier call may have done it. Do not tell anyone that it was done or that it was not, before that is known. This call did not run. Do not try again. Ask a person to check to Ana in the target system. The write is 57671c7454b7/1: with `plotarmor settle`, that person can say what became of it.
```

List the writes in doubt. The file is the one that `Armor` gets as `actions`:

```sh
.venv/bin/plotarmor settle letter-claims.db
```

```text
57671c7454b7/1  send_letter  local/default  call-c3db96e35d6c429e in run-9a6e2c5696704a4daca560a416738051  3 s ago
```

The first word names the write, as in the text that the agent got. The ids of the call and the run differ each time. The list holds no values, because the file has only their hashes: find them in the record of the run.

**`No write is in doubt.` right after the timeout is no all-clear.** A write is listed only when the tool can no longer be working on it: the sum of `timeout_ms`, `settle_ms` and 2 seconds after its start. Here that is 3 seconds.

Look in the target system, and then say what you found, with one of these commands:

```sh
.venv/bin/plotarmor settle letter-claims.db 57671c7454b7/1 --happened --by Ana --reason "in the outbox"
.venv/bin/plotarmor settle letter-claims.db 57671c7454b7/1 --did-not-happen --by Ana --reason "not in the outbox"
```

They print:

```text
57671c7454b7/1  send_letter: It is done, and the agent is told so.
```

```text
57671c7454b7/1  send_letter: It did not happen. The next call makes it.
```

- **`--happened`:** a repeat is refused as done. Add `--effect-id ID` with the id of the record. The agent is told the id if the tool declares `effect_id_field`.
- **`--did-not-happen`:** the next call with this write makes it. Say it only when you are sure: if the write is there after all, the customer gets two.
- If you have made the write by hand, say `--happened` with the id of your record.

The name, the reason and the time stay with the write in the claims file. The command exits with 0 when it is done, and with 2 when nothing was changed. **With the service**, the claims are not in a file, and the command does not reach them. A person with a key that has the scope `settle` uses the function below. [service.md](service.md#what-it-does-not-do-yet) shows how.

From Python: `settle(store, org_id, project_id, action_key, slot, happened=..., person=..., reason=...)`.

## When the store fails

This is about the claims file. For the service, see [how long the agent waits](service.md#how-long-the-agent-waits). The log `plotarmor.shield` and the exception `ActionStoreError` say what happened.

| Message | What to do |
|---|---|
| `stayed locked for 1.5 seconds` | Another process holds the file, such as a backup or an open database tool. Close it. `Armor(..., store_timeout=...)` waits longer: the default is 2 seconds, and three quarters of it are for the lock |
| `the disk ... is full` | Make room. No claim was half stored |
| `is damaged` | Stop the agents and restore the file from a backup. Writes that were made since the backup are unknown to it: check them by hand |
| `was replaced while it was in use`, `is gone` | Put the same file back, or stop all agents before you start with a new one |
| `is not an action store`, `has schema version` | The path belongs to something else, or to another version of PlotArmor |

Stop the agents before you copy or move the file, or copy it with `sqlite3 claims.db ".backup copy.db"`.

## Limits

- A guarded write is slow: it waits for the disk twice. On the laptop of [overhead.md](overhead.md#against-the-budget) that added 34 to 58 ms at p95, over the budget of 10 ms.
- A repeat of an unclear write can wait until the first one can no longer be running: up to the sum of `timeout_ms`, `settle_ms` and 2 seconds.
- Nothing is ever deleted from the claims file. It grows with each new write, and holds the results of the tools without the fields in `redact`.
- If a process stands still just before the tool writes, for more than 1 second, a repeat in another process can be made as well. Only a target system that takes an idempotency key can stop that.

## Check it

```sh
.venv/bin/python -m unittest discover -s tests -p "test_shield*.py"     # under a minute, ends with OK
```

This runs 5,000 random scenarios and kills real processes at every step. Two commands do more of the same. They are heavy, so run them alone:

```sh
.venv/bin/python -m tests.test_shield_model 5000 50000                   # other scenarios, on 4 cores
.venv/bin/python -m tests.test_shield_crash 100                          # more processes killed at random moments
```

A new `ActionStore` must pass `ActionStoreConformance` in [tests/action_store.py](../tests/action_store.py).

## Owner

The Shield lane owns this page and the `shield/` package. The owner of the agent owns the declarations of the tools, `timeout_ms` above all, and names the person who settles writes in doubt.
