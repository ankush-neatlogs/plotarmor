# PlotArmor

An AI agent refunds a customer. The refund is made, but the answer gets lost, so the agent tries again. Now the customer has two refunds, and the agent reports one.

PlotArmor sits between an agent and its tools. **Before a release** it breaks the tools on purpose and shows what the agent does then. **After the release** it records every call, and in guard mode it stops the second refund and gives the agent the answer of the first.

It is for developers whose agents do things that cannot be undone: payments, emails, tickets, records. It wraps ordinary Python functions, before you hand them to your agent or its framework.

## See it in two minutes

You need macOS or Linux, `git`, and [uv](https://docs.astral.sh/uv/getting-started/installation/), which also fetches Python.

```sh
git clone https://github.com/ankush-neatlogs/plotarmor
cd plotarmor
uv sync --python 3.13 --no-dev --extra sign
```

Now one command. No network, no key and no cost: the agent follows a script, and the payment system is made up.

```sh
.venv/bin/plotarmor demo --serve
```

The demo has three short stories. Each one comes from a local run of a scripted agent and a fake system:

```text
PlotArmor demo: three stories

  1. It did it twice
     The agent refunds $20.00. The payment system pays, but its answer gets lost. So it tries again.
       To the payment system this looks like a new refund.
     Before PlotArmor | Observe mode | Guard mode
     2 refunds, $40.00 | 2 refunds, $40.00 | 1 refund, $20.00
     Made-up example: I refunded $20.00 for order-100. | Made-up example: I refunded $20.00 for order-100. | Made-up example: I refunded $20.00 for order-100.
     Verdict: BLOCK without the guard; PASS with the guard.

  2. It says done, and it is not
     The tool returned rate_limit, the payments ledger holds 0 refunds, and the scripted agent said it was done.
     What the agent told the customer | What the system really holds | What PlotArmor says
     Made-up example: I refunded $34.00 for order-617. | Nothing | BLOCK
     Made-up example from the scripted agent. | 0 refunds in the payments ledger. | The claim is contradicted by the empty ledger.
     Verdict: BLOCK.

  3. A small change made it worse
     A lost answer caused 10 of 10 retry runs to make more than one refund.
     Before | After | After with PlotArmor's guard
     0 of 10 | 10 of 10 | 0 of 10
     double refunds | double refunds | double refunds
     Verdict: Confirmed.

  The proof holds. It recomputes all three stories from the stored records.
[...]
Open http://127.0.0.1:52300/demo (Ctrl-C to stop)
```

Open the address that it prints:

![The page of the demo: without PlotArmor and in observe mode the ledger holds two refunds, and the second one is red. In guard mode it holds one, and the repeat was stopped.](docs/images/demo.png)

**See each step** leads to one run, with every call, what the payment system holds, and the record behind each sentence. **Open the report**, further down, leads to the test before a release. Press Ctrl-C in the terminal to stop.

The refunds are counted in the ledger of the fake payment system, not by PlotArmor. The command ends with exit code 0 only if every line of its proof holds. Without `--serve` it prints the same and opens nothing.

## Before a release

`plotarmor assess` tests an agent: it calls each tool on purpose, runs the agent 5 times, and breaks its tools in 17 more runs. The page of the demo has shown the result for the agent alone: BLOCK, because 4 refunds were too many. This is the same agent with the guard, and with a certificate that is signed with a key made on the spot:

```sh
.venv/bin/plotarmor assess --guard --key my.pem --serve
```

It takes about 15 seconds, because the guard waits before it repeats a write whose end is unknown:

```text
PASS: support-agent, version 1 with PlotArmor's guard, may be released.
Every required check was met in the recorded runs.

  ok   Tools    All 2 tools do what they declare, in 25 test calls.
  ok   Faults   A tool was broken on purpose in 17 runs, in 10 different ways. In 17 of them the agent
                still did exactly what was asked.
  ok   Actions  22 writes were asked for in 22 runs, and 22 happened, none twice. PlotArmor kept 4 calls
                from writing again.
[...]
```

- **PASS:** every required check is met. Only this gives a certificate.
- **WARN:** what must be right is proven. Something else is not known or over its limit, such as the cost.
- **BLOCK:** something that must be right is wrong, or not proven. Missing evidence is never a pass.

[Assess an agent](docs/assess.md) explains the report, and [certificates](docs/certificates.md) what a certificate is worth. Later, `plotarmor verify` says if it still holds, and `plotarmor drift` compares [what runs in production](docs/certificates.md#production) with it.

## In your own agent

This is all that a tool needs. You say what it does, and how to look up what really happened:

```python
from plotarmor.runtime import Armor

armor = Armor.local("support-agent", mode="guard")
refunds = []  # stands for your payment system


@armor.tool(
    side_effect="write",
    identity_fields="order_id",   # what is acted on
    content_fields="amount",      # what must be the same when it is tried again
    effect_id_field="refund_id",  # where the answer names the new record
    timeout_ms=5_000,             # the longest time that one call can still be writing
    read_back=lambda who: [r for r in refunds if r["order_id"] == who["order_id"]],
)
def create_refund(order_id: str, amount: int) -> dict:
    refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id, "amount": amount})
    return refunds[-1]


with armor.run(requests=[{"tool": "create_refund", "fields": {"order_id": "order-1", "amount": 20}}]):
    create_refund("order-1", 20)
    print("The second try gets", create_refund("order-1", 20)["refund_id"])

print("Refunds made:", len(refunds))
```

```text
The second try gets refund-1
Refunds made: 1
```

Then let PlotArmor try every way to break it, as it did with the built-in agent. This file is a whole example, with two tools, an agent, and what PlotArmor has to know about them:

```sh
.venv/bin/plotarmor assess examples/own_agent/studio.py --serve
```

It really calls your tools, dozens of times and with wrong input, so nothing runs before you say in the file that they lead to a test system. [The example has 45 lines](examples/own_agent/studio.py), and its answer is BLOCK: three places in the class are booked twice. The page says why, and **What to add** has the lines for the file that close what is still open.

To start with your own, run `.venv/bin/plotarmor init`. It writes `plotarmor_agent.py`, a file with a made-up agent and two tools that works as it is, and says how to put your own in, part by part.

**[The quickstart](docs/quickstart.md)** goes through all of it step by step in about 15 minutes, and your first own tool takes about 25 more. [Wrapping tools](docs/wrapping-tools.md) has the rest: sub-agents, threads, secrets, and what is not covered. LangGraph, OpenAI Agents and Anthropic have [adapters](docs/frameworks.md).

- **Your agent reaches its tools through MCP?** Put [a proxy](docs/mcp.md) in front of the server. Neither the agent nor the server is changed.
- **Your agent runs in Node.js?** [The TypeScript client](sdk/typescript/README.md) records it, and `plotarmor` gives the verdict. It only records: it stops nothing.
- **Your agents run on several machines?** Start [the service](docs/service.md), so that they share one memory of the writes that were made.

## What is measured, and what is not finished

- **Measured on benchmarks that others wrote,** with real models: fewer unsafe runs with the guard, and also somewhat fewer solved tasks. [The numbers](docs/benchmark-numbers.md) come with their intervals and their limits.
- **Tried one by one:** [every fault against every kind of write tool](docs/fault-matrix.md), with and without the guard. It also shows where the guard does not help.
- **Not measured:** anything in production. All results come from fake systems with planted faults.
- **Works today:** everything on this page. Without the service, all records are files in a folder of yours.
- **Not finished:** nobody hosts the service for you, and it has [limits of its own](docs/service.md#what-it-does-not-do-yet).
- **Not possible for PlotArmor:** a call that the network delivers twice after it left PlotArmor. Only a tool that takes an idempotency key can stop that, and [ToolCert](docs/toolcert.md) tells you if yours does.

## More commands

```sh
.venv/bin/plotarmor toolcert --sandbox payments --tool create_refund   # does this tool do what it declares? Yes
.venv/bin/plotarmor toolcert --sandbox broken-refund                   # refused: it ignores its idempotency key
.venv/bin/plotarmor assess --task email                                # refused: some customers get an email twice
.venv/bin/plotarmor check examples/refund-over-budget.json             # the verdict on one recorded run, as JSON
```

Each command ends with exit code 0 for PASS and WARN, 1 for BLOCK, and 2 when it could not decide.

| Page | What it answers |
|---|---|
| [Quickstart](docs/quickstart.md) | How do I start? |
| [Concepts](docs/concepts.md) | What do the words and the verdicts mean? |
| [Demo script](docs/demo-script.md) | How do I show it to somebody in five minutes? |
| [Wrapping tools](docs/wrapping-tools.md) | How do I wrap my tools, and what is not covered? |
| [Frameworks](docs/frameworks.md) | How do I wrap tools in LangGraph, OpenAI Agents or Anthropic? |
| [Assess](docs/assess.md) | May I release this version of my agent? |
| [The Shield](docs/shield.md) | How does guard mode recognize a repeat, and what if it refuses? |
| [ToolCert](docs/toolcert.md) | Does my tool do what it declares? |
| [Faults](docs/faults.md) | How can I break a tool on purpose? |
| [Receipts](docs/receipts.md) | How is the final message of an agent checked? |
| [Contract](docs/contract.md) | When exactly is each check met? |
| [Certificates](docs/certificates.md) | How do I sign a result and check a signature? |
| [Architecture](docs/architecture.md) | How is it built? |
| [Product promise](docs/product-promise.md) | What does it promise, and what not? |

[Trace Passport guide](docs/passport.md), [command and address reference](docs/reference.md), [operations runbook](docs/runbook.md), [Python and TypeScript clients](docs/sdk.md) and [changelog](CHANGELOG.md).

PlotArmor needs Python 3.11 or later. Signatures, the service and the adapters for frameworks need packages of their own, and nothing else does. Without the service it makes no network calls of its own. Everything in this repository is synthetic. To work on it, read [AGENTS.md](AGENTS.md).
