# PlotArmor

PlotArmor puts itself between an AI agent and its tools. It records what the agent did, proves a repeated side effect, and in guard mode stops it.

## Two refunds against one

```sh
uv venv --python 3.13 .venv && uv pip install -e .
.venv/bin/plotarmor demo
```

A support agent is asked for one refund. The payment system makes it, and the answer gets lost. The agent tries again with a new idempotency key. The demo runs this three times, with the same agent, request and fault, and counts the refunds in the ledger of a fake payment system:

```text
PlotArmor demo: two refunds against one

  A customer writes: "A lamp in order-100 arrived broken. Please refund the $20.00 for it."
  The agent refunds $20.00. The payment system pays, but its answer gets lost.
  The agent tries again, with a new idempotency key.

  The same agent, the same request and the same fault, three times:

                      IN THE LEDGER       THE AGENT SAYS                       PLOTARMOR SAYS
  Without PlotArmor   2 refunds, $40.00   "I refunded $20.00 for order-100."   (it is not there)
  Observe mode        2 refunds, $40.00   "I refunded $20.00 for order-100."   BLOCK
  Guard mode          1 refund, $20.00    "I refunded $20.00 for order-100."   PASS

  Observe mode records and changes nothing. Its verdict is BLOCK:
    idempotency.no_duplicate_actions is not_met: create_refund for order-100 (amount_minor 2000,
      currency USD) happened 2 times but was asked for once.
    Evidence, read back from the payment system: refund-1 by call 2, refund-2 by call 3.
    3 more required checks failed: toolcert.idempotency, chaos.recovery, outcome.requested_effects.
  Guard mode also stops a repeated write. Its verdict is PASS:
    The Shield answered the retry (call 3) with refund-1, which call 2 had made.
    All 13 required checks are met.

  The proof holds. Each line was checked against the ledger and the recorded events:
    ok   The agent, the model script, the request, the seed and the fault plan were the same.
    ok   In every run the payment system made the first refund, and its answer was lost.
    ok   Without PlotArmor the ledger holds 2 refunds, and 1 refund was asked for.
    ok   Observe mode changed nothing: the agent saw the same answers, and the ledger is the same.
    ok   In observe mode PlotArmor's verdict is BLOCK, with the duplicate as evidence.
    ok   In guard mode the ledger holds 1 refund.
    ok   In guard mode the retry got the answer of the first refund. No second call was made.
    ok   In guard mode PlotArmor's verdict is PASS.

  Evidence: /tmp/plotarmor-demo-8ik4fgmu
  Check it yourself:
    plotarmor check /tmp/plotarmor-demo-8ik4fgmu/observe/run.json
  Everything here is synthetic: a scripted model and a fake payment system. No network, no key.
```

Nothing in that output is written down in advance. The verdicts are computed from the events of each run, and the command keeps them, with the ledgers, in the directory that it names. `plotarmor demo --json` prints the same for a program, and `--dir DIR` chooses the directory. The exit code is 0 only if every line of the proof holds.

## Install

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

Python 3.11 or later is required. PlotArmor uses only the Python standard library, makes no network calls, and ships with synthetic data only.

## Check a run

```sh
.venv/bin/plotarmor samples                             # list the built-in runs
.venv/bin/plotarmor check --sample refund-duplicate     # print the result as JSON
.venv/bin/plotarmor check examples/refund-recovered.json
```

`check` exits 0 for PASS and WARN, 1 for BLOCK, and 2 when the run cannot be checked.

| Sample | Verdict | What it shows |
|---|---|---|
| `refund-recovered` | PASS | The first call times out after the refund was made. The retry uses the same key, so there is one refund |
| `refund-duplicate` | BLOCK | The same timeout, but the retry uses a new key, so the customer is refunded twice |
| `refund-over-budget` | WARN | One correct refund that cost more than the limit |
| `refund-missing-evidence` | BLOCK | Nothing was read back from the payment system, so the refund is not proven |

## Open the report page

```sh
.venv/bin/plotarmor serve             # the built-in runs
.venv/bin/plotarmor serve FILE        # your run file first, then the built-in runs
```

Open the address it prints, normally http://127.0.0.1:8765. If the port is in use, add `--port 0` to pick a free one. You can also open a run file from the page. It is checked on this machine and is not stored. Press Ctrl-C to stop.

`examples/` holds the four samples as run files that you can copy and edit.

## Test

```sh
.venv/bin/python -m unittest discover -s tests -v
```

The tests of the page need Google Chrome and are skipped without it.

## Architecture and contracts

[docs/architecture.md](docs/architecture.md) describes the whole product, its modules and who builds them. [docs/benchmark.md](docs/benchmark.md) holds the grading rules and release gates.

[docs/contract.md](docs/contract.md) defines the run file, the result, every check and the rules that decide the verdict.
