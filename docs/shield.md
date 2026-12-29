# The Shield: stop a repeated write

A refund is made, but its answer gets lost. The agent tries again. The Shield answers the second try with the first refund, and the customer gets one.

It stores a claim before each write. After a timeout it looks in the target system before anything is written again. Fixed rules decide, and no model takes part. The Shield is the guard mode of [`Armor`](wrapping-tools.md#observe-and-guard), and of the [proxy for MCP servers](mcp.md). [Architecture, section 4](architecture.md#4-the-shield-idem-001-002-009-010) has the exact rules.

## What it promises, and what not

**It promises:** for a write tool that is declared as below, the agent makes no more writes than the requests of the run ask for, and one if nothing says how many. This holds after a lost answer, a crash and a restart, and for several processes that use the same claims file, or the same [service](service.md). If nobody can tell whether a write happened, it is not repeated, and a person decides.

With only a number to read, the promise is weaker: it holds only as far as nobody else moves that number. [Below](#when-only-a-number-can-be-read) is what can go wrong.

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

## Guard limits and request scope

Guard mode can enforce a complete request list, a tool list, and run limits.
These settings are off by default, so old runs keep the same decisions and hashes.

```python
from plotarmor.runtime import Armor

armor = Armor(
    "refund-agent", "1", mode="guard", events="events.db", actions="claims.db",
    requests_complete=True, tools=("create_refund",), max_calls=4,
    max_seconds=30, max_cost_usd=0.05,
)
with armor.run(
    task_id="ticket-5",
    requests=[{"tool": "create_refund", "fields": {"order_id": "order-1", "amount": 20}}],
) as run:
    create_refund("order-1", 20)
```

A complete request list refuses another tool, another identity, another named value, or an extra write.
It uses the normal form for numbers, spaces, and list order.
A field that the request does not name does not refuse the call.
A free-text field marked `worded_by_agent` does not refuse a different wording.

Without `requests_complete=True`, a request list does not refuse a call.
Without a request record, PlotArmor cannot know what the customer asked for.
It records that fact once and lets the call go through.
An empty complete list means that every write is refused.
PlotArmor does not understand the task by itself.

`tools` refuses a read or write whose name is not in the list.
`max_calls` counts reads and writes before the tool starts.
`max_seconds` starts when the run starts.
`max_cost_usd` counts only costs recorded with `run.usage`.
It does not count tool costs.
An unknown cost is not zero.
PlotArmor refuses the next call and says that the limit cannot be kept.
Give PlotArmor the cost, or remove `max_cost_usd`, before the next call.
A running call is not cut off when a limit is reached.

A complete request count is reserved under the run lock before a write.
A Shield replay or refusal gives the count back.
Two calls in one run cannot use the same request count at the same time.
A restart or a second process starts a new request count.
A handoff to another process carries the request list but starts new counters.
It can allow the same requested write again.
Use one process, or persist the counters outside PlotArmor, when this limit must cross processes.

Observe mode records the decision with `enforced=False` and lets the tool run.
Each policy refusal has `refused_by` set to `requests`, `tools`, or `limit`.
Older Shield refusals and `shield_failed` can have no `refused_by`.
The refusal text says what the task allows and tells the agent to ask the customer or stop.
It does not suggest another way to make the side effect.

The claim store still decides duplicate writes in one transaction on SQLite and Postgres.
Sub-agents in one process share the call, time, cost, and request counters.
A handoff to another process starts new counters.
A restart keeps claim state, but it does not restore costs that were never recorded.

## What you need

Answer these questions for each write tool, where you wrap it:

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

**Which records to return.** For the Shield every returned record is a write that happened.

- A write that is still going on, such as a refund with the status `processing`, must be in the list. If you leave it out, the Shield takes it for lost and makes a second one. If it can still fail, declare it as a [job](#when-the-tool-only-starts-a-job) instead. Then leave it out until it has succeeded: "not there" counts only when the job must be over.
- A write that failed, so that nothing was done, must not be in it. If you return it, the agent's next try is answered with the failed record, and the refund is never made. The Shield does not look at a `status`.
- If the tool itself answers with a record that says `failed`, that answer ends the write, also if `read_back` leaves the record out. Let the tool raise an error instead, and declare it in `errors` if it guarantees that nothing was written.

A tool that only sets a state, such as a status or the content of a file, needs none of this. Declare `idempotency: natural`, and every call goes through. Do not declare it for a tool that adds something or sends something.

**What can your system tell?** Take the first line that fits:

| Your system | Declare |
|---|---|
| Lists the records, such as the refunds of an order | `read_back`, as in the example above |
| Lists nothing, and shows a balance or a count that the write moves | `total` and `read_total`: [when only a number can be read](#when-only-a-number-can-be-read). It is weaker than a list |
| Can tell nothing | Nothing. After a lost answer the write is never repeated, and [a person settles it](#settling-a-write-in-doubt) |

If the tool only starts a job, declare [`job` and `job_status`](#when-the-tool-only-starts-a-job) as well. The [MCP proxy](mcp.md) cannot declare a total or a job yet.

### When only a number can be read

Some systems list no records and show only a number, such as the credit on a telephone card or the free places in a course. Then declare that number in place of a `read_back`.

Save this as `try_total.py`. The system shows the credit of a card and no list of top-ups. Both first calls end with a timeout. The first one was made, and the second one got lost:

```python
from plotarmor.interfaces import FoundTotal, WriteRefused
from plotarmor.runtime import Armor
from plotarmor.schema import Total

armor = Armor("top-up-agent", "1", mode="guard", events="top-up-events.db", actions="top-up-claims.db")
credit = {"phone-1": 5, "phone-2": 5}  # stands for the telephone system. It shows the credit, and no list of top-ups

calls = []


def read_credit(identity):
    return FoundTotal(credit[identity["phone"]], of=identity["phone"])


@armor.tool(side_effect="irreversible", identity_fields="phone", content_fields="amount", timeout_ms=1000,
            total=Total("credit", settle_ms=0, other_writers="none", step_field="amount"), read_total=read_credit)
def top_up(phone: str, amount: int) -> dict:
    calls.append(phone)
    if calls != ["phone-1", "phone-2"]:  # the first call for phone-2 gets lost on the way
        credit[phone] += amount
    if calls.count(phone) == 1:
        raise TimeoutError("no response within 1000 ms")  # the agent sees the same in both cases
    return {"credit": credit[phone]}


with armor.run(task_id="ticket-3"):
    for phone in ("phone-1", "phone-2"):
        for attempt in (1, 2):
            try:
                print(phone, "gets", top_up(phone, 10))
            except (TimeoutError, WriteRefused) as error:
                print(phone, "gets", f"{type(error).__name__}: {error}")
print(credit)
```

```sh
.venv/bin/python try_total.py
```

It takes about three seconds, because PlotArmor waits until the lost call can no longer be made:

```text
phone-1 gets TimeoutError: no response within 1000 ms
phone-1 gets WriteRefused: top_up for phone phone-1 is already done: one write with amount 10. credit went from 5 to 15, which shows it. PlotArmor knows of nothing else that this task has sent. This call did not run, because it would do the same again. The full answer is no longer available. Do not try again. Nothing is left to do about it, so go on with the rest of your work.
phone-2 gets TimeoutError: no response within 1000 ms
phone-2 gets {'credit': 15}
{'phone-1': 15, 'phone-2': 15}
```

Each card has 15, so each top-up was made once.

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

Some tools answer at once with the id of a job, and the write happens later, or never. Then "accepted" is not "done". Declare the job, and a function that asks the system about it.

Save this as `try_job.py`:

```python
from plotarmor.runtime import Armor
from plotarmor.schema import Job

armor = Armor("packing-agent", "1", mode="guard", events="packing-events.db", actions="packing-claims.db")
jobs = {}  # stands for the warehouse


def packing_status(job_id):
    return jobs[job_id]  # "running", "succeeded", "failed" or "unknown"


@armor.tool(side_effect="irreversible", identity_fields="order", content_fields="boxes", timeout_ms=1000,
            job=Job("job_id", timeout_ms=60_000, wait_ms=5_000), job_status=packing_status)
def pack(order: str, boxes: int) -> dict:
    job_id = f"job-{len(jobs) + 1}"
    jobs[job_id] = "running"
    return {"job_id": job_id}


with armor.run(task_id="ticket-4"):
    print("first call:", pack("order-1", 2))
    print("while it is running:", pack("order-1", 2))
    jobs["job-1"] = "failed"
    print("after it has failed:", pack("order-1", 2))
    jobs["job-2"] = "succeeded"
    print("after it has succeeded:", pack("order-1", 2))
print(len(jobs), "jobs")
```

```sh
.venv/bin/python try_job.py
```

```text
first call: {'job_id': 'job-1'}
while it is running: {'job_id': 'job-1'}
after it has failed: {'job_id': 'job-2'}
after it has succeeded: {'job_id': 'job-2'}
2 jobs
```

`Job` names the field of the answer that holds the id, and `timeout_ms` is **the longest time that a job can still be at work after it was accepted. If it is too short, a write can happen twice.** When the agent calls again, PlotArmor asks the system first:

| The system says | The repeat |
|---|---|
| `running` | Gets the first answer again, with the same job id. No second job is started |
| `succeeded` | The same, or the result that the status gives: `JobStatus("succeeded", effect_id=..., result=...)` |
| `failed` | Starts the job again. Say `failed` only if nothing was written and nothing will be |
| `unknown`, or the function fails | Proves nothing. If there is a `read_back` or a `total`, that decides, and "not there" counts only when the job must be over |

If the answer that names the job got lost, nobody can ask for it, and only a `read_back` or a `total` can tell. A repeat then waits until the job must be over. With `wait_ms` it waits no longer than that: it is refused, and the text says when to call again. Without `wait_ms` it waits as long as it takes, so set it if your agent gives up on a slow call.

The limit includes status calls. `wait_ms=0` means "do not wait": the status is still asked, for a second at most. A synchronous status call can continue after the limit, but the Shield ignores its answer. Set a timeout on the connection too. The limit does not interrupt the action store or the initial read.

If two orders share a job id for the same tool in one project, the status cannot identify either job. If neither the status nor a read can tell, the write is in doubt, and a person decides.

**What the status is trusted for.** Nothing can check these for you:

- **A job id is never used again,** also not by another tool or for a job whose answer got lost. Otherwise the status can be about another job, and a write is lost or made twice.
- **`succeeded` alone does not say for which order.** Only a `result` with the identity in it is held against the call.
- **`failed` wins, also if `read_back` shows the record.** The job is then started again, and a second record is made.

## An answer about something else

A tool can answer with success, but about another order, for example because two answers were swapped. The agent gets that answer as it is. PlotArmor does not take it as the proof of the write: something was done, and nobody knows what.

- If `read_back` finds the effect, the next call gets it.
- If it finds nothing, that does not mean "it did not happen", however long ago it was. The write is refused as uncertain and never made again, also after a restart. A person looks and [settles it](#settling-a-write-in-doubt).
- A total that has moved by exactly this write settles it, and one that has not moved says nothing.
- A job is not followed if the tool accepted it for another order. A result of `job_status` that is about another order, another job or another effect than the status itself proves nothing.
- The effect that is found is never given to an equal write of another task whose answer got lost. That one is refused until this one is settled.

PlotArmor compares each field in `identity_fields` that the answer has at its top level, under the same name:

| The answer | Example, for the order "20" | It counts as |
|---|---|---|
| Is equal, apart from spaces around it, or is the same plain number | `20`, `20.0`, `"20"`, `"20.00"` | The thing of the call |
| Has no such field, or null in it | `{"refund_id": "refund-1"}` | It says nothing, so the write counts as done |
| Has anything else | `"21"`, `"020"`, `"+20"`, `"2E1"`, `true` for 1, another case, a day with a time, a list in another order, a value that is no JSON | Something else |

**What it does not see:** an identity that stands deeper in the answer, such as `{"order": {"id": "order-2"}}`, under another name, or in an answer that is text and not an object. If your system answers with its own form of the identity, such as capital letters, let the tool give back the form of the call, or leave the field out.

**What it cannot remember:** if the program dies after the answer and before the claim is updated, or the store fails at that moment, nobody knows that the answer was about something else. The write is then in doubt like any other, and an empty list means "it did not happen".

**When you upgrade,** all processes that share one file of claims need the new version. The first one changes the file, and an older one then refuses it and says so. With a [service](service.md), upgrade the service before its clients.

## A corrected call after an error

The tool answers with an error of its own, such as `invalid_amount`, and the agent calls again with another amount. Whether that call goes through depends on what is known about the first one:

| | The corrected call |
|---|---|
| The error is declared: `errors={"invalid_amount": "no_effect"}` | Goes through at once |
| It is not, and a `read_back` or a `total` shows that nothing was written | Goes through, after the first write can no longer happen: at most `timeout_ms`, `settle_ms`, the `timeout_ms` of its `Job` and two seconds after it began. With `wait_ms` it is refused after that time, and the text says when to call again |
| It is not, and nothing can tell | Is refused. A person decides |

The second row holds within one run, because the error is remembered only there. In a new run the call is refused, and the first values have to be tried again first.

**Declare an error only if the target system guarantees that nothing was written when it comes.** A lost connection, a timeout, a crash or an internal error of the server never guarantees that: with such a declaration a refund that was made is made again. PlotArmor names the line for an error that it does not know, with this condition, and names none if the name of the error says that nobody can know.

### Bulk writes and row identity

A bulk update can touch several rows. PlotArmor must know the rows of each write to prove that retries touch disjoint rows.

If the tool record does not list the changed row IDs, PlotArmor does not guess. It leaves the duplicate check inconclusive and can return BLOCK, even when the final table has the requested values. Add row IDs to the effect record before relying on a retry after a partial update.

## When two are wanted

The Shield never lets through more writes than the requests of the run ask for, and does not hold back one that is still wanted. If a ticket asks for two equal refunds, two calls make two, also if the answer to the first one was lost. Which of the two calls was meant as a retry does not matter: a third call is answered with a refund that is there, or makes the one that got lost.

So `requests` must say what is still wanted from the agent. If a person has already made one of the two by hand, ask for one. PlotArmor currently compares an email recipient list as one whole write and does not subtract earlier deliveries per recipient.

## What each decision means

With `actions` set, a call to a write tool leaves a `shield_decision` in the events, with the reason. A refusal reaches the agent as `WriteRefused`, and its `code` is the decision.

| Decision | Meaning | What to do |
|---|---|---|
| `run` | A new write, or one that is known to have had no effect. The tool ran | Nothing |
| `replay` | It had already happened. The agent got the result of the first write, and the tool did not run | Nothing |
| `not_needed` | The tool declares `idempotency: natural`. The call went through | Nothing, if the declaration is true. [ToolCert](toolcert.md) tests it |
| `unprotected` | The write has no full identity, or was made outside a run. The call went through | Declare `identity_fields` and `timeout_ms`, and call the tool inside `armor.run(...)` |
| `refuse_conflict` | The task has already used this action with other content | Decide which content is right. If both are wanted, put both in the requests of the run |
| `refuse_uncertain` | An earlier call may have written, and nothing can tell, or its answer was [about something else](#an-answer-about-something-else). Every repeat is refused | If the text says when to call again, nothing yet. Else look in the target system, and [settle the write](#settling-a-write-in-doubt). Declare `read_back`, so that it does not happen again |
| `refuse_done` | It was done, but the result is not stored, for example because of `redact` | Nothing. The text says what was done |
| `refuse_limit` | The run call, time or cost limit was reached | Give the missing cost, raise the limit, or stop the run |
| `refuse_not_requested` | The complete request list does not cover this write | Ask the customer to add it, or stop |
| `refuse_tool` | The tool is not in the allowed tool list | Ask the customer to allow it, or stop |
| `requests_unknown` | No request record exists, so PlotArmor cannot know what was asked | Record the request list, or stop |
| `shield_failed` | PlotArmor could not use its claims file, or not reach the service. The write was refused, or let through if the tool has `on_shield_failure: allow` | [Repair the file](#when-the-store-fails), then start the task again. Check by hand the writes that were let through |

In observe mode the decisions are the same, with `enforced: false`: every call went through. This needs `actions=...`, and shows what guard mode would have done.

The text of a refusal says first what is known about the thing itself, and only then that this call did not run and why. If nobody knows, it tells the agent to say neither yes nor no. Then it says what to do next: call again with the same values after some seconds, if PlotArmor may know more by then, or ask a person. It holds the values that the agents of this task have sent, but no field in `redact`, no name that looks like a secret, and no long text.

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

**`No write is in doubt.` right after the timeout is no all-clear.** A write that is unclear is listed at once, with the time from which it can be settled. The sum of `timeout_ms`, `settle_ms` and 2 seconds after its start gives that time. Here that is 3 seconds. A write past that time is ready for the commands below.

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
- A repeat of an unclear write can wait until the first one can no longer be running: up to the sum of `timeout_ms`, `settle_ms`, the `timeout_ms` of its `Job` and 2 seconds. So can [a corrected call after an error](#a-corrected-call-after-an-error). For a job, its own `timeout_ms` is added. `Job(wait_ms=...)` limits the pause, and the repeat is then refused with the time to come back. With `wait_ms=0`, the Shield makes no pause but permits one status call for at most one second, and ignores a late answer.
- With a total, many writes at the same time on one number stay in doubt.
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
