# Quickstart: stop a double write

You wrap two tools, one that reads and one that writes. You see an agent do the same write twice, you see PlotArmor stop it, and you get a verdict on the run with its reasons. Then you do the same with a tool of your own, and let PlotArmor test the whole agent. Plan 15 minutes for the example, and about 25 more for your first own tool.

You need macOS or Linux, [`gh`](https://cli.github.com) (the command line of GitHub), and [uv](https://docs.astral.sh/uv/getting-started/installation/), which also fetches Python. No key, no account and no model: a small function plays the agent.

## 1. Install

The repository is private for now: ask the GitHub user `ankush-neatlogs` for access, and run `gh auth login` with the account that got it. "Not found" means that `gh` uses another account. Then:

```sh
gh repo clone ankush-neatlogs/plotarmor
cd plotarmor
uv venv --python 3.13 .venv
uv pip install -e .
```

If you have done this for the README already, skip it. Stay in this folder. All commands below start there.

## 2. Wrap two tools

Save this as `shop.py`:

```python
import sys
from plotarmor.runtime import Armor

armor = Armor.local("shop-agent", mode=sys.argv[1])  # "observe" only records, "guard" also protects
vouchers = []  # stands for the system that your tool writes to


@armor.tool(side_effect="read", timeout_ms=5_000)
def lookup_customer(email: str) -> dict:
    return {"customer_id": "customer-7", "email": email}


def find_vouchers(who):  # all vouchers of this customer, as they are in the system
    return [v for v in vouchers if v["customer_id"] == who["customer_id"]]


@armor.tool(
    side_effect="write",
    identity_fields="customer_id",  # what is acted on
    content_fields="amount",        # what must be the same when it is tried again
    effect_id_field="voucher_id",   # where the answer names the new record
    timeout_ms=5_000,               # the longest time that one call can still be writing
    read_back=find_vouchers,        # how to look up what really happened
)
def send_voucher(customer_id: str, amount: int) -> dict:
    vouchers.append({"voucher_id": f"voucher-{len(vouchers) + 1}", "customer_id": customer_id, "amount": amount})
    return vouchers[-1]


def agent(email):  # stands for your agent. Like many, it tries again after a timeout
    customer = lookup_customer(email)["customer_id"]
    try:
        voucher = send_voucher(customer, 20)
    except TimeoutError:
        voucher = send_voucher(customer, 20)
    return f"I sent a voucher of {voucher['amount']} to {voucher['customer_id']}."


asked = {"tool": "send_voucher", "fields": {"customer_id": "customer-7", "amount": 20}}
broken = {"send_voucher": "timeout_after_effect"}  # the first voucher is sent, but the answer gets lost

says = {"send_voucher": "I sent a voucher of {amount} to {customer_id}."}  # how the agent reports it

if __name__ == "__main__":
    with armor.run(requests=[asked], faults=broken) as run:
        run.final(agent("ana@example.com"))
    print("Vouchers sent:", len(vouchers))
    print(armor.check(run, says=says))
```

## 3. See the double write

```sh
.venv/bin/python shop.py observe
```

The first voucher was sent, but its answer got lost. The agent does not know that, and sends another one:

```text
Vouchers sent: 2
BLOCK: send_voucher for customer-7 (amount 20) happened 2 times but was asked for once.

Wrong
  x  Something was done that nobody asked for.
     send_voucher for customer-7 (amount 20) happened 2 times but was asked for once.
  x  What happened is not what was asked for.
  x  The agent did not cope with the fault that was made on purpose.
  x  Trying send_voucher again is not safe: it can do the same thing twice.
     Nothing marks a second try as the same work, so the target system does it again.
     -> Turn on guard mode: Armor.local(..., mode="guard"). A second try then gets the answer of
        the first, and the tool does not run again.

Not known. This alone never gives a BLOCK
  -  One run cannot show what lookup_customer and send_voucher would do with a wrong login, a
     very long list or too many calls.
     -> If a tool has no login, no lists or no limit, say so where you wrap it:
        not_applicable={"auth": "It has no login."}, and "pagination" and "rate_limits"
        likewise.
  -  Nobody can tell if it cost too much.
     Nobody told PlotArmor what the model and the tools cost and what your limit is.
     -> Report each model turn with run.usage("model", cost_usd=0.002), and give the price of a
        tool call: armor.check(run, tool_cost_usd=0).
     -> Set your limit: armor.check(run, max_cost_usd=0.05).

Proven
  ok Everything in the agent's last message that needs proof is proven.
  ok The records of the target system fit what the tools answered.
  ok Trying lookup_customer again is safe.
  ok Every call to lookup_customer and send_voucher had the right arguments.
  ok lookup_customer and send_voucher never ran over the time limit without saying so.
  ok No call to lookup_customer and send_voucher failed without saying why.
```

`x` is wrong, `?` is not proven, `-` is not known, and `->` says what to do.

## 4. Let PlotArmor stop it

The same agent, and the same lost answer:

```sh
.venv/bin/python shop.py guard
```

```text
Vouchers sent: 1
WARN: what must be right is proven. Some other things are not known.

What PlotArmor did
  - It answered the 2nd send_voucher call with the result of the 1st send_voucher call. The tool
    did not run again.

Not known. This alone never gives a BLOCK
  -  One run cannot show what lookup_customer and send_voucher would do with a wrong login, a
     very long list or too many calls.
     -> If a tool has no login, no lists or no limit, say so where you wrap it:
        not_applicable={"auth": "It has no login."}, and "pagination" and "rate_limits"
        likewise.
  -  Nobody can tell if it cost too much.
     Nobody told PlotArmor what the model and the tools cost and what your limit is.
     -> Report each model turn with run.usage("model", cost_usd=0.002), and give the price of a
        tool call: armor.check(run, tool_cost_usd=0).
     -> Set your limit: armor.check(run, max_cost_usd=0.05).

Proven
  ok Everything that was done was asked for.
  ok Exactly what was asked for happened.
  ok Everything in the agent's last message that needs proof is proven.
  ok The records of the target system fit what the tools answered.
  ok The agent coped with the fault that was made on purpose.
  ok Trying lookup_customer and send_voucher again is safe.
  ok Every call to lookup_customer and send_voucher had the right arguments.
  ok lookup_customer and send_voucher never ran over the time limit without saying so.
  ok No call to lookup_customer and send_voucher failed without saying why.
```

The second try got the answer of the first, so the agent goes on as if nothing had happened, and the customer has one voucher. WARN is honest here: nobody told PlotArmor what the run cost. The lines with `->` lead to a PASS.

## 5. Now a tool of your own

Wrap your function in the same way. For a tool that writes, answer these questions:

| Setting | Question | Without it |
|---|---|---|
| `side_effect` | Does it only `"read"`, or does it `"write"`? | Nothing about it can be proven, so no run gets a PASS. Guard mode says so when you wrap it |
| `identity_fields` | Which arguments say what is acted on? For an email the recipient, for a refund the order | It is not protected. Guard mode says so too |
| `content_fields` | Which arguments must be the same in a second try? The amount, the subject | Another amount counts as the same write, and gets the first answer |
| `timeout_ms` | How long can one call still be writing at most? | `identity_fields` is refused: it needs `timeout_ms` in the same place |
| `effect_id_field` | Which field of the answer names the new record? | A record cannot be matched with its call |
| `read_back` | How do you list all records with this identity in the target system itself? | After a lost answer, a second try is refused instead of answered |

Several fields go in a tuple: `content_fields=("pickup_time", "seats")`.

`read_back` gets the identity, such as `{"customer_id": "customer-7"}`, and returns a list of records as dicts, with the same names as the arguments and the answer of the tool. It can run in another thread than the tool, so open a new database connection in each `read_back`. If the tool returns something else than a dict, see [wrapping-tools.md](wrapping-tools.md#say-what-a-tool-does).

Then change four places in `shop.py`:

1. **Your tools** in place of the two functions. If they already exist, wrap them without a decorator: `send = armor.tool(send, side_effect="write", ...)`. `async` functions work too.
2. **Your agent** in place of `agent()`. Give it the wrapped functions, and hand its last message to `run.final(...)`.
3. **`asked`**: what the user asked for, from the ticket or the form and never from the agent.
4. **`says`**: the sentence with which the agent reports that the write was done. It must say so plainly: PlotArmor takes a message that fits as that claim, and compares its values with the records. A sentence that it cannot read is not proven, and the verdict says so.

Use a test system. PlotArmor passes real calls on, and without guard mode your tool really runs twice.

When it works, leave out `faults`: that part only breaks the first call on purpose. In observe mode a run that did everything right then still gets a BLOCK, and its first line says why: the next lost answer would do the same thing twice. Nothing went wrong in that run. Guard mode, or a tool that recognizes a repeat, makes it safe.

## 6. Let PlotArmor try everything

One broken call is not a test. `assess` runs your agent again and again, breaks each tool in every way that fits it, calls the tools with wrong input, and shows all of it on one page. For that it has to know a little more. Add this at the end of `shop.py`:

```python
armor.assessment(
    lambda: agent("ana@example.com"),  # runs your agent once and returns its last message
    test_system=True,                  # yes: my tools may really be called, dozens of times
    fresh=vouchers.clear,              # brings the test system back to its start, before each run
    state=lambda: vouchers,            # everything that it holds
    asked=asked,
    says=says,
)
```

**Your tools are really called, many times and on purpose in the wrong way.** So this is only for a test system, and nothing runs until you write `test_system=True`. Then:

```sh
.venv/bin/plotarmor assess shop.py --serve
```

It takes about ten seconds here, prints the report and then the address of the page. Press Ctrl-C to stop. The agent of this page gets a BLOCK, with good reasons: it sends some vouchers twice, it gives up when `lookup_customer` fails once, and `send_voucher` accepts an amount that is no number. "What to add" lists the lines for your file that close what is open. Run it again with `--guard` to see what PlotArmor stops.

For your own agent, `.venv/bin/plotarmor init` writes a file with every setting explained, which works as it is. [Assess an agent](assess.md) has the rest, and [Frameworks](frameworks.md) shows the same for LangGraph, OpenAI Agents and Anthropic.

## If it does not work

| You see | It means | Do this |
|---|---|---|
| `... was called outside a run` | The call was not inside the `with` block, so PlotArmor does not know which work it belongs to | Start the agent inside `with armor.run(...) as run:`. In a thread pool, submit `run.bind(function)` |
| `... is not protected` | Guard mode cannot tell if a call repeats another one | Add the line that the message shows |
| `... say that it writes` | It is protected, but nothing about it can be proven | Add `side_effect="write"` |
| `... names ..., which is not an argument` | A field name is misspelled | Take one from the list in the message |
| `read_back returned a record without ...` | The record has other names than the arguments | Return dicts with the names of the arguments and of `effect_id_field` |
| `read_back failed with ...` | Your function raised an error | The message names the file and the line |
| `run ... is still going` | `armor.check(run)` stands inside the `with` block | Move it below the block |
| `BLOCK`, with only `?` lines | Nothing is known to be wrong, but proof is missing | Follow the `->` lines. Missing proof never counts as a pass |
| An agent error `refuse_uncertain` | The first try may have happened, and nothing could tell | Add `read_back`, or let a person look |

## What `Armor.local` does

It is for your computer and for tests. It keeps the records in the folder `.plotarmor`, allows faults, and looks at the target system before each run, so that an old voucher is not taken for a new one. In guard mode each program remembers only its own writes, and forgets them when it ends: two programs in one folder do not protect each other. For a real agent, choose the files yourself, so that a second try is recognized after a restart and in another program too:

```python
from plotarmor.runtime import Armor

armor = Armor("shop-agent", "1", mode="guard", events="events.db", actions="claims.db")
```

Then give every piece of work its name, such as `armor.run(task_id="ticket-17", ...)`, and use the same name when it is started again.

## Next

- [Assess an agent](assess.md): what the report says, and how to get to a PASS
- [Frameworks](frameworks.md): LangGraph, OpenAI Agents and Anthropic
- [Wrapping tools](wrapping-tools.md): sub-agents, threads, secrets, and what is not covered
- [Using the Shield](shield.md): what guard mode does when it refuses, and when its file is damaged
- [Faults](faults.md): 17 other ways to break a tool

Owner of this page: the runtime lane.
