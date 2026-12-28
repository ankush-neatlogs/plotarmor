# PlotArmor economics

This page says what each economics number means, how to compute it from events, and how to check it.
All money is a whole number of millionths of a US dollar (`microusd`). No calculation uses floating point.

## Price input model (ECON-001)

`PriceTable` is a versioned table. It has a price for each model and a price for each tool call:

- `ModelPrice.input`: microusd for one million input tokens.
- `ModelPrice.cached_input`: microusd for one million cached input tokens. `null` means the normal input price.
- `ModelPrice.output`: microusd for one million output tokens.
- `PriceTable.tool_call_microusd`: microusd for one call of a tool.

`PriceSchedule` adds the date from which each table applies (`PriceEntry.effective_from_ms`). `load_price_schedule(path)` reads this JSON shape:

```json
{"schema_version": "plotarmor.price-schedule/v1", "entries": [{"effective_from": "2026-01-01", "table": {}}]}
```

`PriceSchedule.at(at_ms)` returns the latest table with `effective_from_ms <= at_ms`. It returns `None` before the first date.
The shipped file `src/plotarmor/economics/synthetic_prices.json` has synthetic names and is for tests and examples.

`PriceTable.cost_of(usage)` applies `input`, `cached_input` and `output` to `ModelUsage`. It rounds up to a whole microusd.
It returns `None` for an unknown model, a missing token count, or cached tokens above input tokens. An unknown price is unknown, never zero.

The schema record `PriceTable` has no effective date field. `economics` wraps it in `PriceSchedule`.
If the schema must store the date, the contract owner must add an optional field.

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

- `total_microusd`: sum of the four groups. It is `null` when no run in the set has a known cost. When some runs have a known cost and others do not, it is the sum of the known runs and `total_is_lower_bound` is `true`.
- `useful_microusd`, `retry_microusd`, `duplicate_microusd`, `fallback_microusd`: group sums. Every group is `null` when `total_microusd` is `null`.
- `successes`: number of runs with `successes == 1`.
- `attempts`: number of runs in the set.
- `cost_per_success_microusd`: `ceil(total_microusd / successes)`. It is `null` when `successes` is 0 or when any run is unknown. It is never 0 or infinity.
- `unknown_run_ids`: runs with unknown cost or unknown outcome. This list makes `cost_per_success_microusd` `null`.
- `unknown_cost_run_ids` and `unknown_cost_runs`: runs with unknown cost.
- `unknown_runs`: number of runs with unknown cost or outcome.
- `total_is_lower_bound`: `true` when `total_microusd` is a number and `unknown_cost_run_ids` is not empty. Then `total_microusd` is a lower bound, not a plain total.
- `costs_per_run`: per-run total in `run_id` order. `known_run_costs(summary)` returns whole numbers only and raises if a cost is unknown.

`to_outcome_economics(...)` produces the stored `plotarmor.schema.OutcomeEconomics` record for a scope. It refuses when `total_microusd` is `null`, because that schema record needs whole numbers.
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

Verification command: `.venv/bin/python -m unittest discover -s tests`.
