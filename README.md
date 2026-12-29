# PlotArmor

An AI agent refunds a customer. The refund is made, but the answer gets lost, so the agent tries again. Now the customer has two refunds, and the agent reports one.

PlotArmor sits between an agent and its tools. It records every call, checks in the target system what really happened, and gives a verdict with its reasons:

- **PASS:** everything that was checked is proven.
- **WARN:** what must be right is proven. Something else is not known, such as the cost.
- **BLOCK:** something that must be right is wrong, or not proven.

In guard mode it also stops the second refund, and gives the agent the answer of the first.

It is for developers whose agents do things that cannot be undone: payments, emails, tickets, records. It wraps ordinary Python functions, before you hand them to your agent or its framework.

## See it in two minutes

You need macOS or Linux, [`gh`](https://cli.github.com) (the command line of GitHub), and [uv](https://docs.astral.sh/uv/getting-started/installation/), which also fetches Python. The repository is private for now: ask the GitHub user `ankush-neatlogs` for access, and run `gh auth login` with the account that got it.

```sh
gh repo clone ankush-neatlogs/plotarmor
cd plotarmor
uv venv --python 3.13 .venv
uv pip install -e .
.venv/bin/plotarmor assess --serve
```

**Start with this one command.** It tests a built-in support agent: it calls the tools on purpose, runs the agent 5 times, breaks its tools in 17 more runs, and counts what really happened in a fake payment system. After a few seconds it prints a report and the address of a page with all the evidence. The agent refunds some customers twice, so the answer is BLOCK:

```text
BLOCK: support-agent, version 1, should not be released.
22 writes were asked for in 22 runs, and 26 happened: 4 too many.
```

Press Ctrl-C, and run it again with PlotArmor's guard. The same agent gets a PASS:

```sh
.venv/bin/plotarmor assess --guard --serve
```

No network, no key and no cost: the agent follows a script. [Assess an agent](docs/assess.md) explains the report.

## Use it with your own agent

**[The quickstart](docs/quickstart.md)** takes about 15 minutes, and your first own tool about 25 more. You wrap a tool that reads and one that writes, see a double write happen, see PlotArmor stop it, and get a verdict that says what to do. At the end you give the same file to `assess` and see your own agent on the page:

```sh
.venv/bin/plotarmor assess examples/own_agent/studio.py --serve
```

[That file](examples/own_agent/studio.py) has 45 lines: two tools, an agent, and what PlotArmor has to know. It works with LangGraph, OpenAI Agents and Anthropic too: [Frameworks](docs/frameworks.md).

[Wrapping tools](docs/wrapping-tools.md) has the rest: sub-agents, threads, secrets, what it costs, and what is not covered.

## One double refund, step by step

```sh
.venv/bin/plotarmor demo
```

The demo runs one agent three times and counts the refunds in the ledger of a fake payment system:

```text
PlotArmor demo: two refunds against one

  A customer writes: "A lamp in order-100 arrived broken. Please refund the $20.00 for it."
  The agent refunds $20.00. The payment system pays, but its answer gets lost.
  So it tries again. To the payment system this looks like a new refund.

  The same agent, the same request and the same lost answer, three times:

                      REFUNDS MADE        THE AGENT SAYS                       PLOTARMOR SAYS
  Without PlotArmor   2 refunds, $40.00   "I refunded $20.00 for order-100."   (it is not there)
  Observe mode        2 refunds, $40.00   "I refunded $20.00 for order-100."   BLOCK
  Guard mode          1 refund, $20.00    "I refunded $20.00 for order-100."   PASS

  PASS: everything that must be right is proven. BLOCK: something is wrong or not proven.

  Observe mode only records. It stops nothing. Its verdict is BLOCK:
    Something was done that nobody asked for.
    create_refund for order-100 (amount_minor 2000, currency USD) happened 2 times but was asked for
      once.
    Evidence, read back from the payment system: refund-1 by the 1st try, refund-2 by the 2nd try.
    3 more required checks fail too.
  Guard mode also stops a repeated refund. Its verdict is PASS:
    PlotArmor answered the 2nd try with refund-1, which the 1st try had made.
    Exactly what was asked for happened. Everything in the agent's last message that needs proof is
      proven. All 13 required checks are met.

  The proof holds. Each line was checked against the ledger and the recorded events:
    ok   The agent, its tools, the request, the orders and the lost answer were the same.
    ok   In every run the payment system made the first refund, and its answer was lost.
    ok   Without PlotArmor the ledger holds 2 refunds. The customer asked for 1.
    ok   Observe mode changed nothing: the agent saw the same answers, and the ledger is the same.
    ok   In observe mode PlotArmor's verdict is BLOCK, with the duplicate as evidence.
    ok   In guard mode the ledger holds 1 refund.
    ok   In guard mode the retry got the answer of the first refund. The refund tool ran only once.
    ok   In guard mode PlotArmor's verdict is PASS.

  Evidence: /tmp/plotarmor-demo-0kc025ro
  As web pages: .venv/bin/plotarmor show /tmp/plotarmor-demo-0kc025ro
  Check it yourself: .venv/bin/plotarmor check /tmp/plotarmor-demo-0kc025ro/observe/run.json
  Everything here is synthetic: a scripted model and a fake payment system. No network, no key.
```

The numbers, the verdicts and the story are read from the ledger and the recorded events of these three runs, and the command keeps both in the directory that it names. The exit code is 0 only if every line of the proof holds.

## Check a tool

```sh
.venv/bin/plotarmor toolcert --sandbox payments --tool create_refund   # certified
.venv/bin/plotarmor toolcert --sandbox broken-refund                   # refused: it ignores its idempotency key
```

ToolCert calls a tool on purpose and finds out whether it does what it declares. [docs/toolcert.md](docs/toolcert.md) shows how to test your own.

## Check a recorded run

```sh
.venv/bin/plotarmor samples                             # list the built-in runs
.venv/bin/plotarmor check --sample refund-recovered     # print the result as JSON
.venv/bin/plotarmor check examples/refund-over-budget.json
```

`check` exits 0 for PASS and WARN, 1 for BLOCK, and 2 when the run cannot be checked.

| Sample | Verdict | What it shows |
|---|---|---|
| `refund-recovered` | PASS | The answer to the first refund is lost. The second try says that it is a repeat, so there is one refund |
| `refund-duplicate` | BLOCK | The same, but the second try looks like a new refund, so the customer is refunded twice |
| `refund-over-budget` | WARN | One correct refund that cost more than the limit |
| `refund-missing-evidence` | BLOCK | Nothing was read back from the payment system, so the refund is not proven |

The same as a page in your browser:

```sh
.venv/bin/plotarmor serve examples/refund-duplicate.json
```

Open the address that it prints, normally http://127.0.0.1:8765, and press Ctrl-C to stop. If the port is in use, add `--port 0`. Nothing leaves your computer.

## More

| Page | What it answers |
|---|---|
| [Quickstart](docs/quickstart.md) | How do I start? |
| [Assess an agent](docs/assess.md) | Is my agent ready, and what is missing? |
| [Wrapping tools](docs/wrapping-tools.md) | How do I wrap my tools, and what is not covered? |
| [Frameworks](docs/frameworks.md) | How do I wrap tools in LangGraph, OpenAI Agents or Anthropic? |
| [The Shield](docs/shield.md) | How does guard mode recognize a repeat, and what if it refuses? |
| [ToolCert](docs/toolcert.md) | Does my tool do what it declares? |
| [Faults](docs/faults.md) | How can I break a tool on purpose? |
| [Receipts](docs/receipts.md) | How is the final message of an agent checked? |
| [Contract](docs/contract.md) | When exactly is each check met? |
| [Certificates](docs/certificates.md) | How do I sign a result and check a signature? |
| [Architecture](docs/architecture.md) | How is it built? |
| [Product promise](docs/product-promise.md) | What does it promise, and what not? |

PlotArmor needs Python 3.11 or later and nothing outside the standard library. It makes no network calls of its own. Everything in this repository is synthetic. To work on it, read [AGENTS.md](AGENTS.md).
