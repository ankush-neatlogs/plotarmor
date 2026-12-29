# Offline Astra benchmark run plan

Status: plan only. No benchmark or provider call runs in this change.

Product revision: `fa5827e1aba4d8e4878597fe9f21e548bf64dd87`.
Use reviewed budget machinery `33cde38`, ACID `aae6867`, and tau2 `412d500`.

## Budget

Saved DeepSeek spend: `$17.61162990`.
Remaining from the `$200` limit: `$182.38837010`.

| Evidence | Cost |
|---|---:|
| `acid-bench/runs/deepseek-1214.ledger.jsonl` | `$5.79639000` |
| `tau2/runs/live/ledgers/deepseek-1214.jsonl` | `$4.87549560` |
| `tau2/runs/live/ledgers-guard/deepseek-1214.jsonl` | `$5.16042465` |
| SafeRetry raw tokens: 6,921,715 input and 653,133 output | `$1.43013705` |
| SafeRetry guard tokens: 1,655,160 input and 168,181 output | `$0.34918260` |

SafeRetry prices are `$0.15` input and `$0.60` output per million tokens.
Old ledgers have no reservation IDs. Never reuse them for requests.

Use only this new root:

```text
$HOME/.t3/scratch/plotarmor-external/astra-plan-fa5827e/
```

| New ledger | Cap |
|---|---:|
| `ledgers/smoke-acid-astra.jsonl` | `$50` |
| `ledgers/smoke-tau2-astra/astra.jsonl` | `$50` |
| `ledgers/smoke-tau2-astra/deepseek-1214.jsonl` | `$10` |
| `ledgers/full-tau2-astra/astra.jsonl` | `$2,400` |
| `ledgers/full-tau2-astra/deepseek-1214.jsonl` | `$172.38837010` |

New DeepSeek caps sum to `$182.38837010`.
New Astra caps sum to `$2,500`.

## Pinned models and revisions

the third-party gateway serves `gpt-6.3-astra`.
The tau2 command requests `openai/gpt-6.3-astra`.
The tau2 customer requests `openrouter/deepseek/deepseek-v4.1-flash-1214`.

- ACID-Bench: `c8ed9f76862cf4d48382441e0630c621bcfe0415`, declarations `1`.
- tau2-bench: `9daa383b5fe51615248e320759c86a9e100ba5fa`, declarations `2`.
- SafeRetry-Bench: `0a0a61da5186bad2d0c6d6ca904bf6160d167ee7`, declarations `1`.

Astra prices are `$8` input and `$40` output per million tokens.
These prices come from the reviewed tau2 model policy.

## Small trial

Create new output folders:

```text
$HOME/.t3/scratch/plotarmor-external/astra-plan-fa5827e/smoke/acid/
$HOME/.t3/scratch/plotarmor-external/astra-plan-fa5827e/smoke/tau2/
```

Run sides in this order:

1. ACID plain, then guard, one `A-01` scenario and one repeat.
2. tau2 retail raw, then guard, one chosen task and one trial.
3. tau2 airline raw, then guard, one chosen task and one trial.

ACID smoke command:

```sh
$PY -m measurements.acid_bench run \
  --bench "$RUNS/smoke/acid" --model astra --repeats 1 --workers 1 \
  --scenarios A-01 --both --cap-usd 50 \
  --ledger "$RUNS/ledgers/smoke-acid-astra.jsonl" \
  --prices 8 40 --base-url http://127.0.0.1:18765/v1
```

Tau2 smoke uses these options:

```sh
--cap astra=50 --cap deepseek-1214=10
--chosen 0.01 --num-trials 1 --max-concurrency 1
```

Use save names `smoke-retail-raw`, `smoke-retail-guard-v2`, `smoke-airline-raw`, and `smoke-airline-guard-v2`.

## Full tau2 run

Use new output and ledger folders:

```text
$HOME/.t3/scratch/plotarmor-external/astra-plan-fa5827e/full/tau2/
$HOME/.t3/scratch/plotarmor-external/astra-plan-fa5827e/ledgers/full-tau2-astra/
```

Use this command form for each domain and side:

```sh
OPENAI_API_KEY="$GATEWAY_KEY" OPENROUTER_API_KEY="$OPENROUTER_KEY" \
$TAU2_PY "$PA/measurements/tau2/gate.py" \
  --ledgers "$RUNS/ledgers/full-tau2-astra" \
  --cap astra=2400 --cap deepseek-1214=172.38837010 \
  --responses-url http://127.0.0.1:18765/v1 -- \
  $TAU2_PY "$PA/measurements/tau2/run.py" \
  --repo "$TAU2_BENCH" --out "$RUNS/full/tau2" \
  --chosen run --domain DOMAIN \
  --agent-llm openai/gpt-6.3-astra --agent-llm-args '{}' \
  --user-llm openrouter/deepseek/deepseek-v4.1-flash-1214 \
  --num-trials 4 --max-concurrency 4 --auto-resume \
  --save-to SAVE_NAME
```

Run raw before guard for retail and airline.
Use `--guard --declarations 2` for guard sides.
Use four distinct save names.
Do not cut trials because of the cap.

## No repeat and evidence rules

Use `--auto-resume` only for an incomplete pair.
Do not rerun a completed task, trial, seed, model, and side pair.
Keep raw and guard folders separate.
Never change `.plotarmor-budget.json`.
Never replace a bound ledger.

Before a paid call, check clean external revisions and the task list offline.
Check that every output root and ledger is new or empty.
After each side, check results, guard records, served models, unique response IDs, and settled reservations.
Missing or conflicting evidence is not a pass.

Tau2 `--compare` has a fixed DeepSeek plan.
It cannot certify Astra until its plan accepts the Astra model pair.
ACID needs its own recorded Astra plan in `report`.
SafeRetry has no `--compare`; use its fixed matrix and `--table` checks.

## Stop rules

Stop at the first gateway, model, usage, response, ledger, or cap error.
Preserve all output and ledger files.
Mark the run partial and not comparable.
Do not retry the failed request manually.
Do not count a gateway error as an agent result.
Resume only after the error and all evidence checks are resolved.
