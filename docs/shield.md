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
| `job` and `job_status` | Does the tool only start a job, and write later? Then: how long can such a job take, and who knows what became of it? | An accepted job counts as done, also if it fails later |
| `total` and `read_total` | If nothing lists the records: which number does the write move, and how far? | As without a `read_back` |
| `errors` | Which error codes guarantee that nothing was written? | Such an error counts as unknown |
| `redact` | Which result fields must never be stored? | They are stored. With them, a repeat is refused as done instead of answered |

`read_back` must read the target system itself, with the same access as the write, and raise if it cannot. After a lost answer, an empty list means "it did not happen", and the refund is then made. With access to other tenants' data, their refund could be taken for this one.

A tool that only sets a state, such as a status or the content of a file, needs none of this. Declare `idempotency: natural`, and every call goes through. Do not declare it for a tool that adds something or sends something.

### When only a number can be read

Some systems list no records and show only a number, such as the credit on a telephone card or the free places in a course. Then declare that number in place of a `read_back`:

```py
def read_credit(identity):
    return FoundTotal(credit_of(identity["phone"]), of=identity["phone"])

@armor.tool(..., identity_fields="phone", content_fields="amount", read_total=read_credit,
            total=Total("credit", settle_ms=500, other_writers="none", step_field="amount"))
```

`step_field` is the argument that says how far one write moves the number, and `step` a factor: `step=-1` for a write that takes something off. Without `step_field`, one write moves it by `step`, which is 1 for a count. `of` says whose number it is. If two tools move the same number, both must give the same name and the same `of`.

PlotArmor reads the number before each write. If the answer is lost, it reads it again. Moved by exactly this step means that the write happened. Unchanged means that it did not, but only when the tool can no longer be at work. Anything else means that nobody knows, and the repeat is refused.

It is also refused if another write that PlotArmor knows of was under way on the same number at any moment from the first reading until now, whatever the number is. So this works well when few things move one number at the same time, such as the credit of one telephone card, and badly for one number that all agents move.

`settle_ms` is how long after the end of a write a reading may still give the old number. If readings can come from a copy that is behind, it must cover that too. Another write counts as under way until this time has passed after its answer.

Numbers are compared exactly. If the system counts money in binary fractions, 0.1 and 0.2 make 0.30000000000000004, and then nobody knows. So give the smallest unit as a whole number: `FoundTotal(round(balance * 100), ...)` with `step=100`, if the argument `amount` is in dollars. A `Decimal` is fine as it is.

**This is weaker than a record, because a number does not say who moved it.** `other_writers` makes you say so:

| You say | It means |
|---|---|
| `"none"` | You promise that nobody whom PlotArmor does not know moves this number, from `settle_ms` before our first reading until it is known what became of the write |
| `"accepted"` | Somebody may, and you accept both mistakes that this can cause |

What somebody else can cause who moves the number by the same step in that time:

- **In the other direction: a write is made twice.** The top-up of 10 happened, and somebody made calls for 10. The credit is what it was before, so the top-up looks lost and is made again.
- **In the same direction: a write is never made.** The top-up of 10 got lost, and somebody else put 10 on the card. The agent is told that it is done.

So use a number that changes for few other reasons, such as the total of all refunds of one order rather than the balance of an account. A write that PlotArmor let through without protection counts as somebody else, and so does one of a tool that does not declare this number. The record of a decision has the number before and after it, unless its name or that of `step_field` is in `redact`; the claims file always has it.

### When the tool only starts a job

Some tools answer at once with the id of a job, and the write happens later, or never. Then "accepted" is not "done". Declare the job, and a function that asks the system about it:

```py
def packing_status(job_id):
    return warehouse.job(job_id).state     # "running", "succeeded", "failed" or "unknown"

@armor.tool(..., identity_fields="order", content_fields="boxes", timeout_ms=5_000, read_back=find_parcels,
            job=Job("job_id", timeout_ms=600_000, wait_ms=30_000), job_status=packing_status)
```

`Job` names the field of the answer that holds the id, and `timeout_ms` is **the longest time that a job can still be at work after it was accepted. If it is too short, a write can happen twice.** When the agent calls again, PlotArmor asks the system first:

| The system says | The repeat |
|---|---|
| `running` | Gets the first answer again, with the same job id. No second job is started |
| `succeeded` | The same, or the result that the status gives: `JobStatus("succeeded", effect_id=..., result=...)` |
| `failed` | Starts the job again. Say `failed` only if nothing was written and nothing will be |
| `unknown`, or the function fails | Proves nothing. If there is a `read_back` or a `total`, that decides, and "not there" counts only when the job must be over |

If the answer that names the job got lost, nobody can ask for it, and only a `read_back` or a `total` can tell. A repeat then waits until the job must be over. With `wait_ms` it waits no longer than that: it is refused, and the text says when to call again. Without `wait_ms` it waits as long as it takes, so set it if your agent gives up on a slow call.

The limit includes status calls. A zero limit skips the status call. A synchronous status call can continue after the limit, but the Shield ignores its answer. Set a timeout on the connection too. The limit does not interrupt the action store or the initial read.

If two orders share a job id for the same tool in one project, the status cannot identify either job. If neither the status nor a read can tell, the write is in doubt, and a person decides.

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
- A total that has moved by exactly this write settles it, and one that has not moved says nothing.
- A job is not followed if the tool accepted it for another order, or if its result is about another one.
- The effect that is found is never given to an equal write of another task whose answer got lost. That one is refused until this one is settled.

PlotArmor compares each field in `identity_fields` that the answer has at its top level, under the same name:

| The answer | Example, for the order "20" | It counts as |
|---|---|---|
| Is equal, apart from spaces around it, or is the same plain number | `20`, `20.0`, `"20"`, `"20.00"` | The thing of the call |
| Has no such field, or null in it | `{"refund_id": "refund-1"}` | It says nothing, so the write counts as done |
| Has anything else | `"21"`, `"020"`, `"+20"`, `"2E1"`, `true` for 1, another case, a day with a time, a list in another order, a value that is no JSON | Something else |

**What it does not see:** an identity that stands deeper in the answer, such as `{"order": {"id": "order-2"}}`, under another name, or in an answer that is text and not an object. If your system answers with its own form of the identity, such as capital letters, let the tool give back the form of the call, or leave the field out.

**What it cannot remember:** if the program dies after the answer and before the claim is updated, or the store fails at that moment, nobody knows that the answer was about something else. The write is then in doubt like any other, and an empty list means "it did not happen".

All processes that share one file of claims need a version of PlotArmor that knows this rule. An older one makes no second write either, but it waits without an end.

## A corrected call after an error

The tool answers with an error of its own, such as `invalid_amount`, and the agent calls again with another amount. Whether that call goes through depends on what is known about the first one:

| | The corrected call |
|---|---|
| The error is declared: `errors={"invalid_amount": "no_effect"}` | Goes through at once |
| It is not, and a `read_back` or a `total` shows that nothing was written | Goes through, after the first write can no longer happen: at most `timeout_ms`, `settle_ms` and two seconds after it began |
| It is not, and nothing can tell | Is refused. A person decides |

The second row holds within one run, because the error is remembered only there. In a new run the call is refused, and the first values have to be tried again first.

**Declare an error only if the target system guarantees that nothing was written when it comes.** A lost connection, a timeout, a crash or an internal error of the server never guarantees that: with such a declaration a refund that was made is made again. PlotArmor names the line for an error that it does not know, with this condition, and names none if the name of the error says that nobody can know.

## When two are wanted

The Shield never lets through more writes than the requests of the run ask for, and does not hold back one that is still wanted. If a ticket asks for two equal refunds, two calls make two, also if the answer to the first one was lost. Which of the two calls was meant as a retry does not matter: a third call is answered with a refund that is there, or makes the one that got lost.

So `requests` must say what is still wanted from the agent. If a person has already made one of the two by hand, ask for one.

## When the Shield refuses

The agent gets a text that begins with what is known about the refund itself, such as "create_refund for order_id order-1 is already done: refund-1 with amount_minor 5000", and only then says that this call did not run and why. If nobody knows, it tells the agent to say neither yes nor no. Then it says what to do next: call again with the same values after some seconds, if PlotArmor may know more by then, or ask a person. It holds the values that the agents of this task have sent, but no field in `redact`, no name that looks like a secret, and no long text.

| Code | What is known | What a person does |
|---|---|---|
| `refuse_conflict` | The task already used this action with other content | Decide which amount is right. If both are, put both in the requests of the run |
| `refuse_uncertain` | An earlier call may have written, and nothing can tell yet | If the text says when to call again, nothing. Else look in the target system, and settle the write (below). Until then every repeat is refused |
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
