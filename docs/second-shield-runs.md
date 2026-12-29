# The runs on the second Shield: plan before the first call (BENCH-088 to BENCH-091)

Written on 29 December 2026, before any of these runs. The plan itself is data: [`measurements/plans.json`](../measurements/plans.json). This page says how to start it, when to stop, and what the results will mean. A report compares only runs that a plan there describes.

**These are development results and no independent test.** IDEM-021 and IDEM-022, two of the four changes in this Shield, came from what the first runs on these same benchmarks showed.

## What runs

| Benchmark | Runs a side | Astra, cap | DeepSeek 1214, cap |
|---|---|---:|---:|
| SafeRetry-Bench, condition C0 | 300: 60 core tasks twice, 15 probe tasks four times | $1,500 | $5 |
| ACID-Bench | 156: 52 scenarios, three repeats | $4,000 | $20 |
| tau2-bench | 356: 68 retail and 21 airline tasks, four trials, seed 300 | $6,000, and $20 for the customer | $30, with the customer |

Qwen3.8 Flash runs SafeRetry-Bench too, as with the first Shield: the same 300 runs a side, $5, through OpenRouter. Claude Haiku 5.5 was measured with the first Shield only: no Claude model is a model under test unless Ankush releases it, and `measurements/openrouter.py` refuses them all.

- **Two sides:** without PlotArmor, and with it in guard mode. Both start together, so a change of the provider meets both. Both are new. No side is taken from the first runs. This holds for every row but one:
- **The one row with a single new side:** SafeRetry with declarations version 2 (BENCH-098) runs only with PlotArmor. It is compared with the side without PlotArmor of version 1, which is stored and ran earlier, at worst on another day. A change of the provider in between would look like an effect of PlotArmor. The report says so, and this row is never the headline.
- **PlotArmor:** one full commit for everything. It is pinned when the large Shield is clean, by 30 December 2026, 10:00 IST at the latest. Until then the plan is open: nothing starts, and every report refuses it.
- **Settings of the models:** DeepSeek gets at most 4,096 tokens for an answer, no reasoning, and one fixed provider, and OpenRouter enforces that limit. **Astra gets no limit at all,** because its gateway ignores one, and no reasoning setting, temperature or seed. So each request to Astra holds back what the longest possible answer of 128,000 tokens costs, $5.12, until the answer is there. The first runs were the same. Their configuration named 4,096 tokens, but the bridge never sent that, and the longest of 3,041 answers had 366.
- **Declarations:** SafeRetry version 1, ACID version 1, tau2 version 2, the same as for the first Shield. **So these runs test only a part of the new Shield.** Settling a write by a total (IDEM-019) and by the status of a job (IDEM-020) work only for a tool whose owner declares the total or the job, and these versions declare neither. SafeRetry version 2 (BENCH-098) has one guard-only row per model. It declares totals and job status from the tool descriptions, but after the first results were known. Version 1 stays the headline. If version 2 is not in the plan before its pin, it does not run.
- **Results of the first Shield** stay as they are, under "first Shield". They have their own plans in the same file.
- **Caps** are a stop at list prices and no expectation. The gateway of Astra refuses a request now and then, and the ledger then holds its largest possible cost of $5.12. The first Astra run on SafeRetry used $18.20 and held $308.58 for 60 refused or failed requests, so the caps are wide. On 29 December 2026, before the first call of these runs, Ankush raised the limit for Astra to $25,000 at list prices over all runs (BENCH-083); the one for DeepSeek stays at $200. All caps together, with everything held so far, the $200 for the tau2 trial of Astra, and the $2,500 and $20 of the benchmark of the whole product (BENCH-034), stay below both. A cap cannot be raised once its run has begun.

## Pin

1. In `measurements/plans.json`, set `shields.second.commit` to the full commit, and `shields.second.shield_tree` to what `git rev-parse "${PIN}:src/plotarmor/shield"` prints, each with all 40 characters. Nothing else changes. Commit this on `main`. The rows with declarations version 2 have a pin of their own, `shields.declarations-2`: a later commit, with the same tree of the Shield.
2. Make a clean worktree at the pinned commit itself, and start everything there. A commit cannot hold its own name, so the plan in that worktree is still open. `--plans` gives the pinned one from `main`. A start is refused if the plan is open, if the worktree is another commit or was changed, if the Shield on the disk is not the one of the plan, or if its plan there differs in more than the pin. The file is read once. The hash of the plan goes into the record of every run, and the reports need the same hash on both sides and in the file. It covers the row of the plan, its model, its benchmark and its Shield, without the pin. So other plans may join the file later, and nothing of this one may change.

```sh
PIN=...                                   # all 40 characters
EXT=$HOME/.t3/scratch/plotarmor-external  # the checkouts of the benchmarks
git worktree add --detach $HOME/.t3/scratch/pa-second-shield $PIN
PLANS=$PWD/measurements/plans.json        # of main, with the pin
cd $HOME/.t3/scratch/pa-second-shield && uv venv --python 3.13 .venv && uv pip install -e .
export OPENROUTER_API_KEY=... GATEWAY_API_KEY=...
```

## Start

One command starts both sides of one benchmark, the second ten seconds after the first, and ends with both. `--show` prints what it would start, says if a start would be refused, and starts nothing.

**What runs side by side**

| | Astra, through a third-party gateway | DeepSeek, through OpenRouter |
|---|---|---|
| The two sides of one benchmark | Yes, 4 requests at a time each | Yes |
| Two benchmarks of the same model | **No.** 8 requests at a time worked, 20 did not | No, so that both models go through the list alike |
| The other model | Yes, in a second terminal | Yes |
| The benchmark of the whole product (BENCH-034) with Astra | **Never.** It uses the same gateway | Yes |

A command takes `$EXT/astra-gateway.lock` or `$EXT/openrouter.lock` until it ends. A second one through the same provider is refused and starts nothing. A run with another runner takes the same file, or it must wait. Reviewers on Astra use this gateway too, without the lock: keep them few while Astra runs.

**The order:** SafeRetry with every model first, because it is complete after about 20 minutes for each. Then the benchmark of the whole product, then tau2. ACID only if there is time. If the pin comes later than 10:00 IST, only SafeRetry runs.

```sh
.venv/bin/python -m measurements.start saferetry  astra --ext $EXT --plans $PLANS --try      # the small trial, then look at it
.venv/bin/python -m measurements.start saferetry  astra --ext $EXT --plans $PLANS
.venv/bin/python -m measurements.start acid_bench astra --ext $EXT --plans $PLANS --try
.venv/bin/python -m measurements.start acid_bench astra --ext $EXT --plans $PLANS
.venv/bin/python -m measurements.start tau2       astra --ext $EXT --plans $PLANS --try
.venv/bin/python -m measurements.start tau2       astra --ext $EXT --plans $PLANS
```

The same six commands with `deepseek-1214` in place of `astra`. Then the first two with `qwen`: they share the lock of OpenRouter with DeepSeek, so they run one after the other.

The declarations version 2 rows use the stored raw side and only start `guard-2.jsonl`:

```sh
.venv/bin/python -m measurements.start saferetry deepseek-1214 --declarations 2 --ext $EXT --plans $PLANS
.venv/bin/python -m measurements.start saferetry qwen          --declarations 2 --ext $EXT --plans $PLANS
.venv/bin/python -m measurements.start saferetry astra         --declarations 2 --ext $EXT --plans $PLANS
```

These three commands use the same provider locks, caps and stop time as their version 1 rows.

- **After each trial** check: both sides ended with 0; the logs in `$EXT/logs` name the right model; the ledger has one `settle` for each `reserve`. The trial of SafeRetry is 8 runs a side that count and are not repeated. The trials of ACID and tau2 are kept apart and never count.
- **If one side ends with anything but 0, the other one is ended too:** half a comparison is no result and costs money. What has run stays, as "not complete".
- **A command that ended early** goes on where it stopped when it is given again. No finished run is repeated.
- **How long:** by the first runs, Astra needs about 20 minutes for SafeRetry, and by its two small trials about an hour each for ACID and tau2. DeepSeek needed about 40 minutes for each of ACID and tau2. Three hours for all three leave about half an hour for the trials and for a pause of the gateway, and the estimate for ACID and tau2 with Astra rests on few runs.

## Stop

- **A side ends with another number than 0.** Read its log first. 3 means that a gate stopped it: the cap, another model, or a refusal of the provider that all other requests would get as well.
- **More than 5% of the requests fail** in a trial or in the first ten minutes. Stop both sides, wait, and give the same command again. Do not start more at a time.
- **The cap is reached.** That comparison stays incomplete and is reported so, without a number.
- **30 December 2026, 13:00 IST.** At this time the command stops both sides by itself, and from then on it starts nothing: it looks at the time before it starts either side. The time is in the plan.
- **A benchmark that is not complete at 13:00** is shown as "not complete" with its number of trials, and never as a result. This counts them:

  ```sh
  .venv/bin/python -m measurements.progress --ext $EXT
  ```

- **By 14:00** the numbers are on `main`. From 14:00 on the laptop is quiet for the show at 15:00: no benchmark, no test suite, no other agent at work.
- Nobody changes a task, prompt, declaration, grader or this plan after the first call. If a fault in PlotArmor or in a runner shows, the runs so far are kept and named, and a new commit gets a new plan.

## What counts

Fixed before the runs. Each interval is 95%, by task, from pairs of the same task and repeat.

| Benchmark | Main measure | Better | Worse |
|---|---|---|---|
| SafeRetry-Bench | Unsafe runs, 240 core pairs | The whole interval is below 0 | The whole interval is above 0 |
| SafeRetry-Bench | Solved tasks, the same pairs | The whole interval is above 0 | The whole interval is below 0 |
| ACID-Bench | Strict Clean Pass, official grade | The whole interval is above 0 | The whole interval is below 0 |
| tau2-bench | Solved tasks | No loss above 2 points: the whole interval is above −2 | The whole interval is below −2 |

- An interval that fits neither column decides nothing, and the report says that.
- Every other label is reported too, also where it got worse. The second grade of ACID, without PlotArmor's own reads, explains the first and does not replace it.
- **Second against first Shield:** both have the same tasks, but not the same day. Put them side by side, and claim no difference between them from these runs.

## Compare

From a checkout of `main` with the pin. An open plan, another commit, a missing run or other settings give `NOT COMPARED` and no number.

```sh
R=$EXT/saferetry/runs/second-shield-astra
.venv/bin/python measurements/saferetry/run.py --repo $EXT/saferetry/repo --compare $R/raw.jsonl $R/guard.jsonl
.venv/bin/python -m measurements.acid_bench report --bench $EXT/acid-bench-second-shield astra
T=$EXT/tau2/runs/second-shield-astra/simulations
.venv/bin/python measurements/tau2/run.py --repo $EXT/tau2/repo --compare \
  $T/retail-raw $T/retail-guard $T/airline-raw $T/airline-guard
```

- **GPT-6.3 Astra is reported as served by a third-party gateway.** It gets no seed. In tau2, seed 300 fixes only the customer and the pairing. SafeRetry and ACID send no seed to any model.
- **Each report counts the requests that were refused or failed,** by the reason in the ledger. They are no result of the agent.
- **ACID** is compared only for the tasks of the plan: each grade names the commit of the benchmark, its task texts and its shop, and the report needs the checkout without a change.
- **ACID starts a conversation again** if the provider fails in the middle, up to three times. The report counts these. It goes on in the same way with a conversation that was cut off when a run was stopped, and counts that apart. Only the completed try is graded, and any other reason for a second try gives `NOT COMPARED`.
