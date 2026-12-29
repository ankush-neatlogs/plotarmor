# Outcome Economics

Outcome Economics computes the cost of successful outcomes from recorded runs. The referee decides success. The summary puts cost into useful, retry, duplicate and fallback groups. All money is a whole number of millionths of a US dollar (`microusd`). No calculation uses floating point. Missing evidence stays unknown; it is never zero.

This page gives a short local calculation, explains each number, and lists the failure behavior.

## Prerequisites

- Start in a clean checkout of this repository at this commit.
- Use macOS or Linux with [`uv`](https://docs.astral.sh/uv/) and Python 3.13.
- Keep the repository root as the current directory.
- The calculation reads the synthetic samples in `src/plotarmor/fixtures/` and the shipped price table `src/plotarmor/economics/synthetic_prices.json`. It needs no key, account, network service or model call.

Install the package:

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

For an offline install, add `--offline` to both commands. The offline install needs the build dependency `hatchling` in the uv cache. An empty cache fails the install.

## Run the synthetic calculation

Run this command from the repository root. It summarizes the three `refund-*` samples, divides the synthetic infrastructure amount `9000`, evaluates two limits and prices one synthetic model usage. It makes no external request.

```sh
.venv/bin/python - <<'PY'
from plotarmor.economics import (
    InfrastructureCost,
    evaluate_budgets,
    load_synthetic_prices,
    summarize,
)
from plotarmor.fixtures import load_sample
from plotarmor.schema import ModelUsage

summary = summarize(
    [load_sample(name) for name in (
        "refund-recovered",
        "refund-duplicate",
        "refund-over-budget",
    )],
    infrastructure=InfrastructureCost(9000),
)
budgets = evaluate_budgets(
    summary,
    per_run_limit_microusd=50000,
    window_limit_microusd=110000,
)
price = load_synthetic_prices().tables[0].cost_of(
    ModelUsage("u", "synthetic-model-small", 1000, 200, cached_input_tokens=400)
)
print("attempts:", summary.attempts)
print("successes:", summary.successes)
print("total_microusd:", summary.total_microusd)
print("useful_microusd:", summary.useful_microusd)
print("retry_microusd:", summary.retry_microusd)
print("duplicate_microusd:", summary.duplicate_microusd)
print("fallback_microusd:", summary.fallback_microusd)
print("cost_per_success_microusd:", summary.cost_per_success_microusd)
print("infrastructure:", dict(summary.infrastructure.shares))
print("per_run:", budgets.per_run.value)
print("window:", budgets.window.value)
print("price_microusd:", price)
print("total_is_lower_bound:", summary.total_is_lower_bound)
PY
```

Observed output:

```text
attempts: 3
successes: 2
total_microusd: 102500
useful_microusd: 89500
retry_microusd: 6500
duplicate_microusd: 6500
fallback_microusd: 0
cost_per_success_microusd: 51250
infrastructure: {'run-refund-duplicate': 3000, 'run-refund-over-budget': 3000, 'run-refund-recovered': 3000}
per_run: over
window: near
price_microusd: 1040
total_is_lower_bound: False
```

These values match [One worked example](#one-worked-example).

Run the focused economics tests:

```sh
.venv/bin/python -m unittest tests.test_economics
```

The test module checks the price schedule, usage extraction, summary groups, the referee agreement, budgets, exports and the worked example. It uses synthetic data only and makes no model call.

## Failure behavior and remediation

Missing evidence never becomes zero or a pass. The table states what the public functions return or raise, and what to do.

| What you see | Result | What to do |
|---|---|---|
| A run has `usage` as `null` or empty | For that run, every total and group is `null`. `unknown_cost_run_ids` names the run. `cost_per_success_microusd` is `null`. | Record the `model_usage` events and tool calls, compute usage with `usage_from_events` and a price table, and recompute the summary. Never replace a missing amount with `0`. |
| A run has no model usage event, a missing round, a gap in event sequence numbers, or lost events | `usage_from_events` returns `None`. `usage_problem` returns the reason, such as `the run has no model usage event` or `the event sequence has a gap at seq ...`. | Collect or re-record the missing events. For a gap or lost events, use a complete event log. Recompute the summary. |
| A model or tool price is unknown | `PriceTable.cost_of` returns `None` for an unknown model. `usage_from_events` uses the provider `cost_microusd` on the model usage event when present, so an unknown model can still have a known cost. Without `cost_microusd`, an unknown model price or an unknown tool price on a call that needs a tool cost makes `usage_from_events` return `None`, and `usage_problem` names the unknown model or tool. | For a model, add it to the applicable price table or record the provider `cost_microusd` on the model usage event. For a tool, add it to `tool_call_microusd`. Recompute. |
| The price schedule file is missing or invalid | `load_price_schedule` raises `FileNotFoundError` for a missing path and `ContractError` for invalid JSON, an unknown key, a wrong schema version, no tables, a missing date or a bad date. | Pass a readable path. Use `"schema_version": "plotarmor.price-schedule/v1"`, at least one table, and unique dates in `YYYY-MM-DD` form from `1970-01-01` or later. |
| Outcome evidence is missing | The window cost stays known, window `successes` is `0`, and `unknown_run_ids` names the run. `cost_per_success_microusd` is `null`. | Read back the effects from the target system and supply the requests, then recompute. The referee decides success. Do not edit stored records to change it. |
| A run has no successful outcome (`successes` is `0`) | `total_microusd` is known. `cost_per_success_microusd` is `null`, never `0` or infinity. | Repair the failed run, or add successful runs. Do not divide by zero. |
| The cost limit is missing on a run, or runs have different limits | A run with no `policy.max_cost_per_success_microusd` has contract cost check `not_assessed`. Summary `limit_microusd` is `null` when a limit is missing or differs between runs. `evaluate_budgets(summary)` states are `unknown` without explicit limits. | Set `policy.max_cost_per_success_microusd` on every run and recompute. Passing `limit_microusd` to `summarize` sets only the summary limit; it does not change the run policy or the contract check. |
| A window has a known cost and an unknown cost | `total_microusd` is the sum of known runs and `total_is_lower_bound` is `true`. `cost_per_success_microusd` is `null`. | Collect the missing usage for the runs in `unknown_cost_run_ids`. A budget is `over` only when the lower bound already passes its limit. |
| Money is a float or negative, or run ids repeat | The call raises `ContractError` with the field name. No partial summary is returned. | Use non-negative whole `microusd` integers and one entry for each `run_id`. For `allocate_infrastructure`, give at least one unique run id and a non-negative whole amount. |

## Price input model (ECON-001)

`PriceTable` is a versioned table. It has a price for each model and a price for each tool call:

- `ModelPrice.input`: microusd for one million input tokens.
- `ModelPrice.cached_input`: microusd for one million cached input tokens. `null` means the normal input price.
- `ModelPrice.output`: microusd for one million output tokens.
- `PriceTable.tool_call_microusd`: microusd for one call of a tool.
- `PriceTable.applies_from`: the day, in UTC, from which the table applies. Without it a table always applied.

`PriceSchedule` holds the tables of an owner. `load_price_schedule(path)` reads this JSON shape:

```json
{"schema_version": "plotarmor.price-schedule/v1", "tables": [{"applies_from": "2026-01-01", "version": "...", "models": {}}]}
```

`PriceSchedule.at(at_ms)` returns the latest table that applies. It returns `None` before the first date, and for a time that is not known.
The shipped file `src/plotarmor/economics/synthetic_prices.json` has synthetic names and is for tests and examples.

`PriceTable.cost_of(usage)` applies `input`, `cached_input` and `output` to `ModelUsage`. It rounds up to a whole microusd.
It returns `None` for an unknown model, a missing token count, or cached tokens above input tokens. An unknown price is unknown, never zero.

## Usage from events (ECON-002, ECON-003)

`usage_from_events(events, prices)` returns `Usage` items for one run:

- One `model` item for each `model_usage` event, with its `usage_id`, cost, and the call that the turn paid for.
- The turn cost is `cost_microusd` from the provider when present. Else it is `PriceTable.cost_of(turn)`.
- If `chose` names exactly one `ToolCall`, the model item has that call's `call_id`. Else it has `null`.
- One `tool` item for each call that ran, with id `tool-<call_id>` and its tool call price.
- A call that the Shield answered or refused has no tool item.
- One model turn may ask for several tool calls at once. Those calls share that turn and need no other usage item.
- When a run has model usage at all, every round needs it. A tool call that comes after a tool result or a message, with no model usage event in between, means that a model turn is missing, unless an earlier turn names that call in `chose`: a framework may run the calls of one turn one after another. The cost of that run is unknown, and `usage_problem` names the call.
- A lost event (`run_ended.lost_events > 0`) or a gap in the event sequence numbers also makes the cost unknown. `usage_problem` states the reason.
- If there is no model turn or any item has an unknown price, the function returns `None`. A total with a missing part is unknown.

`usage_problem(events, prices)` returns the reason that usage is unknown, or `None` when usage is known.
The `Run` contract is the input to the referee. `runtime.to_run` places these items in `Run.usage`.

## Outcomes and the four groups (ECON-004, ECON-006)

The referee decides success. `outcome.requested_effects` gives `successes`:

- `1` when the outcome is `met`.
- `0` when the outcome is `not_met`.
- `null` when the outcome is `not_assessed` or `inconclusive`.

A run counts as at most one success, however many requests it holds.

Each usage item goes to the first group that fits, exactly as `docs/contract.md` says:

1. **duplicate**: the call produced an effect that no request supports.
2. **retry**: the call has `retry_of`.
3. **fallback**: the call has `fallback_for`.
4. **useful**: all other items.

`summarize(...)` does not repeat this rule. It calls the referee `check_run(run)` and uses `RunResult.economics`.
Thus the summary groups match the referee on every sample in `src/plotarmor/fixtures`.

## Summary numbers (ECON-007)

`summarize(runs, limit_microusd=..., price_table_sha256=..., infrastructure=...)` accepts one `Run` or many `Run` objects.
The result is `EconomicsSummary`:

- `total_microusd`: sum of the four groups. For an empty run set, `summarize([])` returns `0` for `total_microusd` and every group, with `attempts = 0`, `successes = 0` and `cost_per_success_microusd = null`. For a non-empty set with no known cost, it is `null`. When some runs have a known cost and others do not, it is the sum of the known runs and `total_is_lower_bound` is `true`.
- `useful_microusd`, `retry_microusd`, `duplicate_microusd`, `fallback_microusd`: group sums. Every group is `null` when `total_microusd` is `null`.
- `successes`: number of runs with `successes == 1`.
- `attempts`: number of runs in the set.
- `cost_per_success_microusd`: `ceil(total_microusd / successes)`. It is `null` when `successes` is 0 or when any run is unknown. It is never 0 or infinity.
- `unknown_run_ids`: runs with unknown cost or unknown outcome. This list makes `cost_per_success_microusd` `null`.
- `unknown_cost_run_ids` and `unknown_cost_runs`: runs with unknown cost.
- `unknown_runs`: number of runs with unknown cost or outcome.
- `total_is_lower_bound`: `true` when `total_microusd` is a number and `unknown_cost_run_ids` is not empty. Then `total_microusd` is a lower bound, not a plain total.
- `costs_per_run`: per-run total in `run_id` order. `known_run_costs(summary)` returns whole numbers only and raises if a cost is unknown.

`to_outcome_economics(...)` produces the stored `plotarmor.schema.OutcomeEconomics` record for a scope. For a non-empty summary with no known cost, its total and groups are `null` too. For an empty summary, its total and groups are `0`.
`to_dict()` is the data shape for the UI and exports.

ECON-008: variance over repeats belongs to `stats/` on branch `task/stats`. `economics` gives `costs_per_run` and `known_run_costs(summary)` for `stats.summarize_repeats`.

## Infrastructure (ECON-005)

`InfrastructureCost(amount_microusd)` is an owner-stated amount for a window. The rule is `equal_per_run`.
`allocate_infrastructure` divides the amount over the sorted run ids. The base share is `amount // runs`.
The remainder goes one microusd at a time to the first run ids in sorted order. Shares sum to the amount exactly.
`summarize(..., infrastructure=...)` puts the allocation in `summary.infrastructure`. It does not change `total_microusd` or `cost_per_success_microusd`.

## Budgets (ECON-009)

`evaluate_budgets(summary, per_run_limit_microusd=..., window_limit_microusd=...)` calculates only. It sends no alerts. States are:

- `under`: spend is below 80% of the limit.
- `near`: spend is at least 80% of the limit and not over it.
- `over`: spend is above the limit.
- `unknown`: the limit or the cost is unknown.

The 80% threshold uses integer arithmetic: `spend * 5 >= limit * 4`. A lower-bound total is `over` only when the lower bound already passes the limit. Else its state is `unknown`.
`report.per_run` is the worst per-run state. `report.window` is the window state. State order from worst to best: `over`, `unknown`, `near`, `under`.

## Exports (ECON-010)

`export_json(summary)` returns deterministic JSON with `"schema_version": "plotarmor.economics-export/v1"`. It holds all summary fields, per-run rows, and the infrastructure shares.
`export_csv(summary)` returns one row with fixed `CSV_COLUMNS` and the same schema version. The id list columns hold JSON arrays in one cell, so an id with `;` stays one id.
`safe_csv_cell` prefixes `'` to text that starts with `=`, `+`, `-`, `@` or a tab. A real negative number stays a number, for example `-1500`.

## One worked example

The sample names below are from `src/plotarmor/fixtures`: `refund-recovered`, `refund-duplicate`, and `refund-over-budget`.
`tests/test_economics.py` checks every number in this example.

| run | useful | retry | duplicate | fallback | total | successes |
|---|---:|---:|---:|---:|---:|---:|
| `run-refund-duplicate` | 12500 | 0 | 6500 | 0 | 19000 | 0 |
| `run-refund-over-budget` | 64500 | 0 | 0 | 0 | 64500 | 1 |
| `run-refund-recovered` | 12500 | 6500 | 0 | 0 | 19000 | 1 |
| window | 89500 | 6500 | 6500 | 0 | 102500 | 2 |

The window has `attempts = 3` and `cost_per_success_microusd = 51250`. The common limit is `50000`.
The owner states infrastructure cost `9000`. The equal rule gives each run `3000`. The total stays `102500`.
With a per-run limit of `50000`, `per_run` is `over` because one run costs `64500`.
With a window limit of `110000`, `window` is `near` because `102500` is at least 80% of `110000` and not over it.
Price example: `synthetic-model-small` with 1000 input tokens (400 cached) and 200 output tokens costs `1040` microusd.

## Design leaves for the board cards

| card | input | output | owner | invalid states | check |
|---|---|---|---|---|---|
| ECON-001 | price schedule JSON, model prices, tool prices | `PriceSchedule`, `PriceTable`, `None` for unknown | Economics | unknown schema, bad date, duplicate date, unknown key | `tests/test_economics.py` |
| ECON-002 | `model_usage` events, price table | `Usage` items with `call_id` | Economics | missing turn, unknown model, missing tokens | `tests/test_economics.py` |
| ECON-006 | referee `outcome.requested_effects` | `successes`: 1, 0 or `None` | Referee, read by Economics | missing requests or effects gives `None` | `tests/test_economics.py` |
| ECON-009 | summary cost, run limit, window limit | `BudgetReport` states | Economics | negative limit, float, unknown cost | `tests/test_economics.py` |

## Owner

The Economics lane owns this page and the `economics/` package. The agent's owner supplies the price schedule, the cost limits and any infrastructure amount before a run or window. The referee decides success. Do not edit stored records or evidence to change a cost or an outcome.
