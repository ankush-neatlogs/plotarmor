# Using the Shield (IDEM-004, IDEM-007)

The Shield keeps a repeated call from having a second effect: one refund, however often the agent tries. It stores a claim before each write, and after a timeout it looks in the target system before anything is written again. [Architecture, section 4](architecture.md#4-the-shield-idem-001-002-009-010) has the exact rules. This page says how to set it up and what to do when it refuses.

Owner: the Shield lane.

## What you need

- Python 3.11 or later, and PlotArmor installed from a checkout: `uv venv --python 3.13 .venv && uv pip install -e .`
- A folder on a local disk for the action store. All processes of one machine that do the same work must use the same file. Do not put it on a network file system.
- For each write tool, the answers to these questions:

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

A tool that only sets a state, such as a status or the content of a file, needs none of this. Declare `idempotency: natural`, and every call goes through. Do not declare it for a tool that adds something or sends something.

## Try it

The tool below makes the refund and then times out. The agent tries again. Save this as `try_shield.py`:

```python
from plotarmor.chain import Chain
from plotarmor.interfaces import FoundEffect, Invocation, Next, Tool, ToolTimeout, WriteRefused
from plotarmor.schema import AgentVersion, Mode, Plane, ReadBack, RunContext, SideEffectKind, ToolDef
from plotarmor.shield import Shield, SqliteActionStore

refunds = []


def create_refund(order_id, amount_minor):
    refunds.append({"refund_id": "refund-1", "order_id": order_id, "amount_minor": amount_minor})
    raise ToolTimeout("no response within 1000 ms")


def find_refunds(identity):
    return [FoundEffect(r["refund_id"], r, r) for r in refunds if r["order_id"] == identity["order_id"]]


tool = Tool(
    ToolDef(
        name="create_refund",
        version="1",
        input_schema={"type": "object", "properties": {"order_id": {}, "amount_minor": {}}},
        side_effect=SideEffectKind.IRREVERSIBLE,
        timeout_ms=1000,
        identity_fields=("order_id",),
        content_fields=("amount_minor",),
        effect_id_field="refund_id",
        read_back=ReadBack(settle_ms=200),
    ),
    create_refund,
    find_refunds,
)
agent = AgentVersion("refund-agent", "1")
context = RunContext("org-demo", "project-demo", "run-1", agent, Plane.BUILD, Mode.GUARD, task_id="ticket-1")


class Printer:
    """Stands in for the recorder and its log."""

    def handle(self, call):
        return (yield Next(call))

    def record(self, body):
        print("  decision:", body.decision)
        return True


store = SqliteActionStore("actions.db")
chain = Chain(Printer(), Shield(store, Printer()))
for call_id, amount in (("call-1", 5000), ("call-2", 5000), ("call-3", 4000)):
    arguments = {"order_id": "order-1", "amount_minor": amount}
    print(call_id, "refunds", amount)
    try:
        call = Invocation(context, tool, call_id, arguments, lambda: create_refund(**arguments))
        print("  the agent gets", chain.call(call))
    except (ToolTimeout, WriteRefused) as error:
        print(f"  the agent gets {error.code}: {error}")
print(len(refunds), "refund")
store.close()
```

```sh
.venv/bin/python try_shield.py
```

It prints:

```text
call-1 refunds 5000
  decision: run
  the agent gets timeout: no response within 1000 ms
call-2 refunds 5000
  decision: replay
  the agent gets {'refund_id': 'refund-1', 'order_id': 'order-1', 'amount_minor': 5000}
call-3 refunds 4000
  decision: refuse_conflict
  the agent gets refuse_conflict: create_refund for order_id order-1 is already done: refund-1 with amount_minor 5000. Nothing else was sent. Say exactly that to whoever asked for it. This call did not run, because it has another amount_minor. Do not try again with other values. If more is wanted, ask a person.
1 refund
```

Run it a second time, and the first two calls are answered at once and the last line is `0 refund`: `actions.db` still knows the refund. Delete the file to start again. In production, never delete it: with it goes the memory of every write.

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

## When the Shield refuses

The agent gets a text that begins with what is known about the refund itself, such as "create_refund for order_id order-1 is already done: refund-1 with amount_minor 5000", and only then says that this call did not run and why. If nobody knows, it tells the agent to say neither yes nor no. It holds the values that the agents of this task have sent, but no field in `redact`, no name that looks like a secret, and no long text.

| Code | What is known | What a person does |
|---|---|---|
| `refuse_conflict` | The task already used this action with other content | Decide which amount is right. If both are, put both in the requests of the run |
| `refuse_uncertain` | An earlier call may have written, and nothing can tell | Look in the target system, and settle the write (below). Until then every repeat is refused |
| `refuse_done` | It was done, and the result is not stored | Nothing. The message names the effect |
| `shield_failed` | PlotArmor could not use its store | Fix the store, then start the task again |

## Settling a write in doubt

`claims.db` stands for the file that `Armor` gets as `actions`. List the writes in doubt:

```sh
.venv/bin/plotarmor settle claims.db
```

```text
4e1b7b91f01e/1  create_refund  org-demo/project-demo  call-1 in run-1  4 min 10 s ago
```

The first word names the write. It is also in the text that the agent got, and the record of the run has its `action_key` and `slot`. The list holds no values, because the file has only their hashes: find the order in the record of the run. Look in the target system, and then say what you found:

```sh
.venv/bin/plotarmor settle claims.db 4e1b7b91f01e/1 --happened --effect-id re_1 --by Ana --reason "in the dashboard"
.venv/bin/plotarmor settle claims.db 4e1b7b91f01e/1 --did-not-happen --by Ana --reason "not in the dashboard"
```

- **`--happened`:** a repeat is refused as done, and the agent is told so with the id.
- **`--did-not-happen`:** the next call with this write makes it. Say it only when you are sure: if the write is there after all, the customer gets two.
- If you have made the write by hand, say `--happened` with the id of your record.

Only a write in doubt can be settled, and not before the tool can no longer be working on it. The name, the reason and the time stay with the write in the claims file. From Python: `settle(store, org_id, project_id, action_key, slot, happened=..., person=..., reason=...)`.

## When the store fails

The log `plotarmor.shield` and the exception `ActionStoreError` say what happened.

| Message | What to do |
|---|---|
| `stayed locked for 5 seconds` | Another process holds the file, such as a backup or an open database tool. Close it. `SqliteActionStore(path, busy_seconds=...)` waits longer |
| `the disk ... is full` | Make room. No claim was half stored |
| `is damaged` | Stop the agents and restore the file from a backup. Writes that were made since the backup are unknown to it: check them by hand |
| `was replaced while it was in use`, `is gone` | Put the same file back, or stop all agents before you start with a new one |
| `is not an action store`, `has schema version` | The path belongs to something else, or to another version of PlotArmor |

Stop the agents before you copy or move the file, or copy it with `sqlite3 actions.db ".backup copy.db"`.

## Counting decisions

`shield_metrics(events)` counts the decisions by tenant, tool and kind from the recorded events. If `lost_events` or `open_runs` is not 0, the counts can be too low.

## Checking it

```sh
.venv/bin/python -m unittest discover -s tests -p "test_shield*.py"     # about 30 seconds, ends with OK
```

This runs 5,000 random scenarios and kills real processes at every step. Two commands do more of the same. They are heavy, so run them alone:

```sh
.venv/bin/python -m tests.test_shield_model 5000 50000                   # other scenarios, on 4 cores
.venv/bin/python -m tests.test_shield_crash 100                          # more processes killed at random moments
```

A new `ActionStore` must pass `ActionStoreConformance` in [tests/action_store.py](../tests/action_store.py).
