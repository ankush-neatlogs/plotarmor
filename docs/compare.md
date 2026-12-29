# Compare two commits

`plotarmor compare` checks one agent at two commits with one injected fault.

It checks out each commit in a temporary Git worktree. It runs the agent and the fake system on each side. It removes each worktree after the run, including after Ctrl-C. It never changes the user's checkout.

The agent file controls its own mode. A guard setting in the file applies only to that commit. The command has no `--guard` option.

## Command

```sh
plotarmor compare examples/refund_compare_agent.py \
  --base BASE_COMMIT --head HEAD_COMMIT \
  --fault timeout_after_effect --tool create_refund \
  --direction regression --repeats 10
```

The command writes `refund_compare_agent.run_result.json` by default.

The default regression rule uses eight wrong runs. The base must have fewer wrong runs than the head. The default improvement rule uses eight right head runs and at most two right base runs. Use count options to change these numbers.

```sh
plotarmor compare --scenario examples/refund_compare.scenario.json
```

The scenario file supplies the agent, commits, question, optional plain-language `scenario`, fault, expected fake-system records, direction, run count, rule, `right_means`, and `finding_id`.

The reviewer scenario can use these fault names. PlotArmor injects the fault in the right column.

| Reviewer name | Injected fault |
|---|---|
| `timeout` | `timeout_before_effect` |
| `unknown_outcome` | `timeout_after_effect` |
| `rate_limit` | `rate_limit` |
| `partial_result` | `malformed_json` |
| `delivered_twice` | `duplicate_delivery` |
| `server_error` | `disconnect_before_effect` |

If `agent` is null or absent, name the agent file on the command line, as in `plotarmor compare my_agent.py --scenario my.scenario.json`. Without it the command stops with an error that asks for the file.

## Result

The result uses `schemas/pull-request-result.schema.json`.

- `source` is `plotarmor`.
- `model` says `scripted agent` when no real model runs.
- `harness` says what is real and what is synthetic.
- `base` and `head` hold eight-character commit ids.
- `base_commit` and `head_commit` hold the full commit ids.
- `manual` is `true`.
- `direction` is the requested criterion direction.
- `faults` is a list of short fault descriptions.
- `artifacts` contains relative paths, or an empty list.

Each side has `right`, `wrong`, `errors`, and `other`. A run without evidence counts as `errors`. `other` is only for a complete run that is neither right nor wrong. There is no `missing` field.

`right_means` defines a right run. `other_means` describes an other run. `example_wrong_answer` gives the counted fact in our own words. Use `--include-wrong-answer` only when the agent text can become public.

## Outcome rules

The command writes the criterion before the first run.

- A side with no completed run gives `not_assessed`.
- More than 20 percent errors on either side gives `inconclusive`.
- `regression` confirms when head has at least N wrong runs and more wrong runs than base.
- `improvement` confirms when head has at least N right runs and base has at most M right runs.
- `no_change` confirms when both sides have at least N right runs.
- All other complete results give `not_reproduced`.

The direction never changes after the command starts. A result that shows no change keeps its requested direction and uses `not_reproduced`.

## Example

The base agent sends one idempotency key and gives up after the answer is lost. The head agent adds a retry with a new key. The fault is `timeout_after_effect`.

```text
Scenario: The answer of create_refund is lost after the refund was made
Fault injected: The answer is lost after the write in create_refund.
Tool contracts: Tool contracts match for the named tools.

Side  right  wrong  errors  other
base      10      0       0      0
head       0     10       0      0

Outcome: confirmed (regression)
Result: refund_compare_agent.run_result.json
```

The guard commit sets guard mode in its agent file. This command shows the improvement without an option that changes both sides:

```sh
plotarmor compare examples/refund_compare_agent.py \
  --base RETRY_COMMIT --head GUARD_COMMIT \
  --direction improvement --repeats 10
```

## A pull request to show it

`examples/pull_request_agent.py` is the same agent with a fixed mode. No test holds its text, so a pull request can change it. Two changed lines tell the story, one commit for each:

1. The line `return "I could not confirm the refund for order-100."` becomes `answer = create_refund("order-100", 2_000, "USD", idempotency_key="refund-order-100-retry")`. The comparison with the base confirms a regression: two refunds in each run.
2. `mode="observe"` becomes `mode="guard"`. The comparison with the first commit confirms an improvement: one refund in each run.

## Contract changes

The command compares the contracts for the fault tool and expected tools. It reports a plain contract difference. It still keeps the fake-system counts.

## What it does not show

- It does not show production behavior or a real payment system.
- It does not prove behavior for faults that were not injected.
- It does not judge the agent's words.
- It does not prove behavior outside the selected commits, question, fault, expected records, and run count.
- Missing evidence never becomes right.
