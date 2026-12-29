# Wrapping the tools of an agent

New here? Start with the [quickstart](quickstart.md). This page has the details.

PlotArmor records and protects only the tools that you wrap. You need Python 3.11 or later and `uv pip install -e .` in this repository. Save this as `agent.py`, and run it with `.venv/bin/python agent.py`:

```python
from plotarmor.runtime import Armor

armor = Armor.local("support-agent")

@armor.tool
def get_order(order_id: str) -> dict:
    """Look up an order."""
    return {"order_id": order_id, "paid": 50}

with armor.run(task_id="ticket-1") as run:
    get_order("order-1")
    run.final("Your order is paid.")

for event in armor.read(run.id):
    print(event.seq, event.body.kind)
```

It prints `1 run_started`, `2 tool_call`, `3 tool_result`, `4 message` and `5 run_ended`. A call is on disk before the tool starts, so a call that never returns is on record too.

**Two ways to set up:**

| | `Armor.local("agent")` | `Armor("agent", "1", events="events.db")` |
|---|---|---|
| For | Your computer and tests: the build plane | A real agent: the production plane |
| Records | In the folder `.plotarmor` | Where you say |
| Memory of guard mode | Only for this program, until it ends. Two programs in one folder do not share it | In the file that you give as `actions`. A second try after a restart, or in another program with the same file, is recognized too |
| Faults on purpose | Allowed | Refused |
| Looks at the target system before a run | Yes, and waits for it | No, unless you ask for it with `read_before=True` |

`Armor(..., plane="build")` is the first one with files of your own.

A wrapped tool keeps its name, signature, docstring and async nature, and returns and raises the same objects. Wrap first, and then give the tools to the framework. A dict, list or tuple works as well: `tools = armor.wrap([get_order, search])`.

## Say what a tool does

Without more, the side effect of a tool is `unknown`. Then it is recorded, but guard mode cannot protect it and says so, and its checks are `not_assessed`. Declare it:

```python
from plotarmor.schema import RecordStatus

refunds = []

def find_refunds(identity):
    return [r for r in refunds if r["order_id"] == identity["order_id"]]

@armor.tool(
    side_effect="irreversible",      # or read, write, destructive
    identity_fields="order_id",      # which thing it acts on. Several: ("order_id", "line")
    content_fields="amount",         # what must stay the same in a repeat
    worded_by_agent="note",          # string fields whose words the agent may choose
    timeout_ms=30_000,               # the longest time that a call can still be working
    effect_id_field="refund_id",     # where the result names the new record
    status=RecordStatus("status", done=("paid", "open"), failed=("failed", "canceled")),
    read_back=find_refunds,          # lists the records in the target system itself
    redact="note",                   # never stored in events
)
def create_refund(order_id: str, amount: int, note: str = "") -> dict:
    refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id, "amount": amount, "status": "paid"})
    return refunds[-1]
```

**`read_back`** returns a list of records as dicts, each in the form in which the tool returned it. After a lost answer, the agent gets that record as the answer to its second try, with all fields that you return. To keep internal ones from it, leave them out, or declare what the tool returns: with a `TypedDict` as its return type or an `output_schema`, the agent gets only those fields. If the tool returns something else, such as text, return a `FoundEffect` for each record, with `result` for what the tool would have returned. Without `result` the second try is refused, and the agent is told that the work was done:

```python
from plotarmor.interfaces import FoundEffect

sent = {}

@armor.tool(side_effect="write", identity_fields="to", timeout_ms=30_000,
            read_back=lambda who: [FoundEffect(i, {"to": to}, result=f"Sent as {i}") for i, to in sent.items() if to == who["to"]])
def send_letter(to: str) -> str:
    sent[f"letter-{len(sent) + 1}"] = to
    return f"Sent as letter-{len(sent)}"
```

`read_back` can run in another thread than the tool. A database connection that only works in the thread that made it, as in SQLite, has to be opened anew in each `read_back`.

**No list of records?** If your system shows only a balance or a count, declare `total` and `read_total` in place of `read_back`. If your tool only starts a job, declare `job` and `job_status`. [The Shield guide](shield.md#what-you-need) has a small example of each. `armor.check` still needs a `read_back` to say what was done: without one, those checks are `not_assessed`.

**Record status.** If a returned record has a status field, the owner can declare which values settle the write:
`status=RecordStatus("status", done=("paid", "open"), failed=("failed", "canceled"))`. A declared failed value is no effect. A value in neither list is inconclusive. The outcome and duplicate checks use this declaration, and an action receipt is failed or uncertain instead of done. A declared done value overrides the generic word rule, so an honest draft invoice can be proven when `draft` is declared done.

Without this declaration, the Shield keeps its current behavior. In guard mode it may answer a retry with a failed refund, because the Shield tree is frozen. Claims keep the RCPT-005 word rule. A failed record remains a record beside a good record, so outcome and duplicate checks can be `not_met`; the outcome report names the missing status declaration when a record says `failed`, so missing evidence cannot pass.


| The record in the target system | Return it? |
|---|---|
| Done | Yes |
| Still going on, such as a refund that is `processing` | Yes, with its `status`. If you leave it out, guard mode takes the write for lost and makes a second one. If it can still fail, declare a `job`, and return the record only when it has succeeded |
| Failed, declined or cancelled, so that nothing was done | Return it when `status` declares its value as failed. Otherwise leave it out, because the outcome report needs the status declaration |

If the tool itself answers with a record that says `failed`, guard mode takes that answer as the end of the write, and does not let the agent try again, also if `read_back` leaves the record out. This Shield behavior is frozen. Raise an error instead, and declare it as `no_effect` in `errors` if nothing was written.

If a record has a declared status value that is neither done nor failed, the outcome and duplicate checks are inconclusive. Claims still use the RCPT-005 word rule. Without a declaration, a record with `status=failed` or `state=failed` leaves the outcome open and names the missing declaration. Only a declared status field controls the outcome and duplicate checks; `failed: true`, `success: false` and `refund_status` are not read.

Every record needs an id of its own. If a target system uses an id again, for example a fake one in memory that was restarted, guard mode takes the new record for the old one. `Armor.local` forgets with it.

`ToolDef` in [tool.py](../src/plotarmor/schema/tool.py) explains every field. For tools from elsewhere: `armor.wrap(tools, {"search": {"side_effect": "read"}})`.

`worded_by_agent` names top-level input fields whose words the agent may choose. An identity or other named field stays exact for non-string values and for no-space strings containing `@` or a digit. It may name an identity field only when another identity field stays exact. A field that is not named stays exact. It changes request matching only; the Shield and `ExternalAction` still use the same identity fields.

## Observe and guard

| | Observe (default) | Guard |
|---|---|---|
| Set with | `Armor(...)` | `Armor(..., mode="guard", actions="claims.db")` |
| A repeated write | Goes through. With `actions` set, the record shows what guard would do | Gets the first answer, or a `WriteRefused` that says why |
| The event store fails | Nothing changes for the agent. The loss is counted in `run_ended.lost_events` | The same |
| The claim store or the Shield fails | Nothing changes for the agent | `on_shield_failure` of the tool: `refuse` (default) or `allow` |

A store that hangs holds up one call for at most `store_timeout` (2 seconds). While it hangs, later calls and the end of the run do not wait for it. The event store and the claim store each have their own limit. An async tool also waits for the store, so keep the SQLite file on a local disk.

## Which run a call belongs to

- **Tasks and `asyncio.to_thread`:** the run follows by itself.
- **Thread pools and plain threads:** Python does not pass the run on. Use `pool.submit(run.bind(tool), ...)`, or `run.bind(tools)` for all.
- **Sub-agents:** `armor.run()` inside a run makes a sub-agent with the same task, requests and mode. For another process, send `run.delegate("mail-agent").to_dict()` and start it there with `armor.run(handoff=Handoff.from_dict(data))`. Both processes must use the same target system: the first run reads back what both did, with its own `read_back`, and nothing can check that for you.
- **No run:** the call goes through and is recorded as a run of its own, with a warning in the log. In guard mode it is `unprotected`, because nobody knows which work it repeats. The same goes for a call after the run has ended, such as one from a task that is still going, also through `run.bind`.

Use the same `task_id` when work is started again. Otherwise a repeated write looks like new work.

## Check a run

```python
asked = {"tool": "create_refund", "fields": {"order_id": "order-1", "amount": 50}}
with armor.run(requests=[asked]) as run:
    create_refund("order-1", 50)
    run.final("I refunded 50 for order-1.")

report = armor.check(run, says={"create_refund": "I refunded {amount} for {order_id}."})
print({answer.check: answer.status.value for answer in report.answers}["outcome.requested_effects"])
```

It prints `met`. `print(report)` shows the verdict, the reasons in plain words and what to do about each. `report.verdict` is PASS, WARN or BLOCK, and `report.answers` holds the names of the checks for a program. [contract.md](contract.md) says when each one is met.

| Tell PlotArmor | With | Otherwise |
|---|---|---|
| What was asked for, from a source outside the agent | `armor.run(requests=[...])` | Nobody can tell if a write was wanted: BLOCK |
| The last message of the agent | `run.final(text)`, or `run.final(await agent())`. Something that is still to be awaited is refused with a `TypeError`: the agent has not run | What it said stays open: WARN, or BLOCK if you demand claims with `says=` |
| How the agent words what a tool did | `armor.check(run, says={...})`. Sentences about refunds, charges, emails and tickets of the sandbox tools [are known](receipts.md) | A sentence that nobody can read stays open: WARN |
| Which input text the agent may choose | `worded_by_agent=("body",)` in `armor.tool(...)` | A named field may differ only when both values are ordinary free text; an unnamed field stays exact |
| What it cost, and your limit | `run.usage("model", cost_usd=0.002)`, `armor.check(run, tool_cost_usd=0, max_cost_usd=0.05)` | No limit: no cost comparison. A limit without prices or usage gives WARN |
| How many consecutive identical lookups to allow | `armor.check(run, max_identical_reads=12)` | More than eight with the same answer give WARN, even without a cost limit |

A different answer can show progress, for example when a job finishes. A write interrupts the sequence. [Cost and waste](contract.md#cost-and-waste-economicscost_per_success) explains how PlotArmor counts the calls.

A sentence in `says` must state plainly that the thing was done. One with "not", "will", "tried" or the like is refused, but only in English: in another language you have to take care yourself. It fits only as a whole, so "I almost refunded 50 for order-1." is not read as a refund. Whatever is left over is not proven.

`armor.check` reads the target system back first. If a `read_back` is async, call `await run.aread_effects()` before it. `to_run(armor.read(run.id))` gives the run in the form of `plotarmor check`.

**New or old?** To show that an effect is new, PlotArmor looks at the target before the run, for each request whose tool has a `read_back`. So a refund that was asked for once and made twice is `not_met`, even if the answer to the first one got lost. An effect that may be older than the run is not blamed on it: its tool then counts as not read back, unless the new effects alone are too many.

| | Build plane (`plane="build"`) | Production |
|---|---|---|
| Looks before the run | Yes, or `read_before=False` | Only with `armor.run(..., read_before=True)` |
| Waits for the answer | For at most `store_timeout` | Never. An answer after the first call to the tool is not used |
| `read_back` is async | Start the run with `async with` | The same |

If the look fails or takes too long, the run goes on without it. A write that finished less than `settle_ms` before the run can still be missing in it, and would then look new.

If the work was started again, the Shield may answer a call with the write of an earlier run. `armor.check` finds that run by itself. With `to_run`, pass `earlier=armor.read_earlier(run.id)`.

## What is not covered

| Not recorded, not protected | What to do |
|---|---|
| A tool that you did not wrap, and HTTP, SQL or shell calls that the agent's code makes directly | Put them in a function and wrap it. PlotArmor cannot see that they are missing |
| Tools that the model provider runs, such as hosted web search, code execution or remote MCP servers | Nothing in your process can see them. Do not use them for writes |
| An agent in another program, such as a CLI agent | Wrap the tools on the side that runs them. If it reaches them through an MCP server over stdio, [put PlotArmor in between](mcp.md) |

| Covered only in part | What happens |
|---|---|
| A tool that makes several writes | It is one call. Make one tool for each write |
| A tool that starts a job and returns at once | The call counts as done, not the job. Wrap the function that waits for it |
| A tool that returns a generator, or an awaitable from a function that is not `async` | It is passed on, and the call is recorded as one that never ended. A generator function is refused when you wrap it |
| A tool object of a framework | `armor.wrap` refuses it. Wrap the function, and make the tool object from it, or use the adapter in [frameworks.md](frameworks.md) |
| A tool that is wrapped again, such as for a fresh fake system in a test loop | The one that the run or a sub-agent in this process called is read back. If one run calls two with a `read_back` of their own, nobody can tell what each did, and it is `not_assessed`: wrap it once for each run, or give both the same `read_back` function. What another process wrapped is not known here. It must use the same target system, and nothing can check that for you |
| A write without `identity_fields`, or outside a run | It goes through. With `actions` set, it is recorded as `unprotected` |
| A value that is not JSON, such as an object or a whole number over 2^53 | The agent gets it. It is taken out of the record by name, and the rest is kept (`partial`). Of a list, the first 1,000 items are kept. Over 256 KiB, only the hash is (`too_large`) |
| A write whose `identity_fields` hold a whole number over 2^53, such as a 64-bit id | It counts as a write without an identity. Pass such ids as text |
| A value under a secret name such as `password`, `db_password`, `openaiApiKey` or `authorization` | It is removed before storage, also inside JSON text. The last words of the name decide: `password_policy_url`, `token_count` and `next_page_token` stay. Names such as `pin`, `cvv` or `card_number` are not recognized: put them in `redact` |
| A secret in free text | `Authorization` and `Cookie` headers, bearer tokens, the password in `scheme://user:password@host` and private key blocks are removed, also from error texts. Others are not found: [security.md](security.md#what-is-never-stored-sec-006) lists them |
| A request for a tool that is not wrapped when the run starts | Its fields are not stored, because nobody knows yet what `redact` says. A tool that another `Armor` of the same project has wrapped is known. Whether it was carried out is then `not_assessed`, and a warning says so. Wrap the tools first |
| A redacted value that comes back elsewhere | It is taken out of error texts, also in part. A result is searched by field names only: name every field that holds it. A piece of 3 characters or fewer is not found |
| The hash of a payload that is `too_large` | It covers the value without the redacted fields, so nobody can use it to try out short secrets |

## What it costs

A wrapped read takes 0.14–0.16 ms more on this laptop (added p50, three runs). [overhead.md](overhead.md) has the measured time for reads, writes, runs, load and memory, the budgets and the command. By default an event survives the end of the process, but the last ones may be lost with the power.

Owner of this page: the runtime lane.
