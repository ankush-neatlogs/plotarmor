# Compare two commits

`plotarmor compare` checks a pull request against its base commit.

It checks out the agent file in two temporary Git worktrees. It runs the same agent and the same injected fault on both sides. It removes both worktrees after the command, including after Ctrl-C. It never changes the user's checkout.

The fake system decides each run. A run is `right` when the requested records change by the requested count. A run is `wrong` when the fake system state does not match that request. A run is `errors` when the run or its fake-system evidence stops. Missing evidence never counts as right.

## Command

```sh
plotarmor compare examples/refund_compare_agent.py \
  --base BASE_COMMIT --head HEAD_COMMIT \
  --fault timeout_after_effect --tool create_refund --repeats 10
```

The agent file must be in a clean Git checkout. Both commits must be full commit IDs. The command writes `refund_compare_agent.run_result.json` by default. Use `--id` or `--output-dir` to change the result path.

The default regression rule is fixed in the result before the first run:

- The head is wrong in at least 0.8 of the runs.
- The base is wrong in at most 0.2 of the runs.

The improvement rule is the mirror image. Use `--head-wrong-at-least` and `--base-wrong-at-most` to set other shares.

## Example

The example agent has no retry at the base commit. The head commit adds a retry around `create_refund` without an idempotency key. The fault loses the answer after the write.

```text
Scenario: examples/refund_compare_agent.py: timeout_after_effect in create_refund
Fault injected: timeout_after_effect in create_refund

Side  right  wrong  errors  missing
base     10      0       0        0
head      0     10       0        0

Outcome: confirmed (regression)
Result: refund_compare_agent.run_result.json
```

A third commit can enable PlotArmor's guard. The same fault then gives zero double refunds in the fake system.

## Result file

The result uses `schemas/pull-request-result.schema.json`. Its required fields are:

- `id`, `scenario`, `base`, `head`, and `runs_per_side`.
- `criterion`, `base_outcome`, and `head_outcome`.
- `outcome`, `manual`, and `direction`.

Each side has `right`, `wrong`, and `errors`. It can also have `missing`. Extra fields are allowed. The `faults` field names the injected fault. The `source` field says `scripted agent` when no real model runs.

`outcome` is `confirmed` for a regression or improvement that meets the rule. `not_reproduced` means all runs have valid evidence but neither rule holds. `inconclusive` means some valid runs exist but too few runs can support a result. `not_assessed` means no valid evidence exists.

## What it does not show

- It does not show production behavior or a real payment system.
- It does not prove behavior for faults that were not injected.
- It does not judge the agent's words.
- It does not prove behavior outside the selected commits, task, fault, and run count.
- A missing or conflicting record stays open; it never becomes a pass.
