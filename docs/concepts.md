# PlotArmor concepts: one request, two refunds

An agent reports one $20 refund. Did the customer get $20 or $40? A timeout does not tell the agent whether the refund failed.

PlotArmor sits between an agent and its tools. It compares three records:

- **Request:** What did the customer ask for?
- **Calls:** What did the agent try, and what answers did it get?
- **Effects:** What did the target system actually change?

Count refunds in the ledger, not calls in the trace. [Receipts](receipts.md) compare the agent's final claims with the records.

## Try it offline

**Prerequisites:** Python 3.11 or later and a macOS or Linux shell with `mktemp`. Start at the root of a clean checkout. The scripted agent uses a fake payment system. You need no network access or key.

```sh
evidence=$(mktemp -d) &&
PYTHONPATH=src python3 -m plotarmor demo --dir "$evidence"
```

Each run starts with a fresh ledger. The first refund succeeds, but the agent gets a timeout. It retries with a new idempotency key. Expect these rows:

```text
  Without PlotArmor   2 refunds, $40.00   "I refunded $20.00 for order-100."   (it is not there)
  Observe mode        2 refunds, $40.00   "I refunded $20.00 for order-100."   BLOCK
  Guard mode          1 refund, $20.00    "I refunded $20.00 for order-100."   PASS
```

**Observe** records both refund calls. Here `BLOCK` reports a duplicate. It does not stop or undo the refund.

**Guard** lets the [Idempotency Shield](shield.md) check the ledger and return the first result without another refund. A new key does not mean a second request.

The demo prints `The proof holds.` and exits `0` because the records support the comparison, including the expected `BLOCK`.

## Check the evidence

The demo prints a `plotarmor check` command for an installed CLI. From the checkout, use this command in the same shell to check the guard run:

```sh
PYTHONPATH=src python3 -m plotarmor check "$evidence/guard/run.json"
```

Fixed rules recompute the verdict from stored records. No model or tool runs again. Expect `"verdict": "PASS"` in the JSON. Read the verdict because `check` exits `0` for both `PASS` and `WARN`.

The `idempotency.no_duplicate_actions` check cites `refund-1`. In `$evidence/observe/result.json`, the same check cites both `refund-1` and `refund-2`.

| If you see | What to do |
|---|---|
| `demo` exits `1` | Do not rely on the comparison. Compare each `FAIL` line with the corresponding `ledger.json` in `raw`, `observe` or `guard`. |
| `check` exits `1` (`BLOCK`) | Inspect the required checks in the JSON. For a duplicate, compare the number of distinct effect IDs with the request count. |
| Either command exits `2` | Read the error on stderr. For a missing file or a nonempty demo directory, repeat both steps with a new `mktemp` directory. |
| `not_assessed` | Collect the missing evidence. Missing evidence never counts as a pass. |
| `inconclusive` | Resolve the conflict between records before you use the result. |

## What the verdict covers

The demo judges individual runs. It does not certify an agent or predict future behavior. A required check that fails or lacks proof gives `BLOCK`.

- **Build Plane:** Before release, the owner sets limits for one agent version. An [assessment](assess.md) tests [tool contracts](toolcert.md), repeats a task and introduces faults. Only a Build `PASS` gives a certificate. `WARN` gives an uncertified baseline. `BLOCK` gives a report only.
- **Production Plane:** After release, a Trace Passport records evidence for a covered run. The [production design](architecture.md#2-the-two-planes) checks a sample of runs for final claims. It compares behavior over a time window with the Build baseline. A production `PASS` never certifies a version.

[Blocking](product-promise.md#operating-modes) a release or new runs requires explicit human approval. Guard mode concerns individual writes, not release decisions.

Owner: the PlotArmor Docs lane (DOC-001).
