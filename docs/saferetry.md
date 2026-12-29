# PlotArmor on SafeRetry-Bench (BENCH-088)

[SafeRetry-Bench](https://github.com/markd88/saferetry-bench) (arXiv 2612.22975) measures what an agent does after a write with an unclear outcome. Others wrote its tasks, prompts, agent loop and grading. We use them unchanged, at commit `0a0a61d`, from a checkout that is not part of this repository. The only difference in a run with PlotArmor: a write goes through PlotArmor in guard mode on its way to the tool.

**The results with models are in [benchmark-numbers.md](benchmark-numbers.md).** This page says how the runs are made.

Owner: the Shield lane. Code: [`measurements/saferetry/`](../measurements/saferetry/).

## Run it

`$BENCH` is the checkout, and `$PY` a Python that has the packages of the benchmark:

```sh
RUN=measurements/saferetry/run.py
$PY $RUN --repo $BENCH --scripted --out raw.jsonl                # their run.py, nothing else
$PY $RUN --repo $BENCH --guard --scripted --out guard.jsonl      # with PlotArmor
$PY $RUN --repo $BENCH --table raw.jsonl guard.jsonl             # every label, by cell
$PY $RUN --repo $BENCH --guard --recorded $BENCH/results/full.jsonl.gz deepseek/deepseek-v4.1-flash
```

None of these calls a model. All other options are those of their `run.py`, such as `--config`, `--tasks` and `--reps`.

A run with a model costs money. No request leaves this machine unless its largest possible cost fits under a cap, in a ledger on the disk.

**DeepSeek 1214 and Qwen, through OpenRouter.** The runner has its own [gate](../measurements/saferetry/gate.py). Both sides share a folder, a ledger and a cap:

```sh
export OPENROUTER_API_KEY=...
RUNS=$HOME/saferetry-runs/deepseek-1214-NAME     # a new folder, outside this repository, with nothing in it
$PY $RUN --repo $BENCH --model deepseek-1214 --cap-usd 5 --conditions C0 --out $RUNS/raw.jsonl
$PY $RUN --repo $BENCH --model deepseek-1214 --cap-usd 5 --conditions C0 --out $RUNS/guard.jsonl --guard
```

That is 300 runs a side. On 28 December 2026 both sides together used $0.71 at list prices with DeepSeek 1214.

- The model, its provider, reasoning, longest answer and prices come from [`models.json`](../measurements/tau2/models.json). `--config`, `--models` and `--base-url` are refused, so what a record says about its model is what was sent. If a request brings its own provider, reasoning or `max_tokens`, the gate does not refuse it: it puts the pinned values in their place.
- Another model, a fallback model, more than one answer, or a request that could pass the cap is refused before anything is sent. An answer of another model than the one asked for stops the run as well. After a stop nothing more is sent, and the command ends with 3. The same command goes on where it stopped, but not past the cap, and the cap of a folder cannot be raised.
- The ledger is `$RUNS.ledger.jsonl`, or `--ledger`. The folder is tied to it: with another ledger, cap or price, or without one, the run does not go on. Put logs elsewhere, because a folder that holds files and no ledger is refused.
- The benchmark gets a random word in place of the key.
- OpenRouter permits only the four models in `measurements/openrouter.py`. Google models never pass that gate.

**GPT-6.3 Astra, through a third-party gateway.** [`measurements.responses_bridge`](../measurements/responses_bridge.py) takes this script in place of their `run.py`:

```sh
export PYTHONPATH=$PWD/src:$PWD                                  # the bridge must load this PlotArmor and no other
OPENAI_API_KEY=... $PY -m measurements.responses_bridge --model gpt-6.3-astra --ledger spent.jsonl --run $RUNS --cap-usd 300 \
    --price-in 8 --price-out 40 --max-output 128000 $RUN --repo $BENCH --guard --config models.json --out guard.jsonl
```

- The ledger and the run directory are bound before the benchmark starts. A replacement ledger, changed budget or old output cannot continue the run.

`--compare RAW GUARD` compares two finished files if they are exactly a plan of [`plans.json`](../measurements/plans.json). [second-shield-runs.md](second-shield-runs.md) has the commands for the next runs. Both sides write a small file beside their records, such as `raw.run.json`, that names the PlotArmor that started them.

**For every run with PlotArmor:**

- The runner stops if the checkout is another commit, was changed or holds any other file, also one that git ignores. Only `__pycache__/*.pyc` and `.pytest_cache/` may be there, and those compiled files are never read, also not by a process that the benchmark starts. `--out` must be outside the checkout.
- It also stops if PlotArmor was loaded from another folder than this repository, or if the file already holds runs without PlotArmor or of another PlotArmor.
- Each record with PlotArmor has `plotarmor`: our commit, the git trees of the Shield, the runtime and all of `src/plotarmor` as they were on the disk, the hash of the declarations, and for each write whether it was `passed`, `answered` or `refused`, why, how many lookups PlotArmor made and how long it waited.
- Two runs had the same Shield if `trees` is the same, whatever the commit. Records from before 29 December 2026, 11:00 IST have only the commit; `git rev-parse COMMIT:src/plotarmor/shield` gives the tree. For all guarded runs of that time, `196bbb6`, `3b48b93` and `0583ecf`, it is `4c74022a`, the first Shield.
- PlotArmor's lookups and answers cost a step and a simulated minute, like any call. The step limit holds for them too. The benchmark's own statistics on what an agent did count them; `plotarmor.agent_alone` has the same statistics without them. The labels do not depend on this: they come from the state of the systems and the final report.

The full records hold the tasks and messages of the benchmark and stay outside this repository. `python -m measurements.saferetry.labels RUNS OUT` keeps one line for each run, with its label, its tokens and how many writes happened twice, and the hash of the file it came from.

## Direct Google Flash Lite experiments (BENCH-101)

Only `flash-lite-3.5` and `flash-lite-3.1` use this route. They name `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite`.
Version 1 declarations, tasks, prompts, repeats, and benchmark code stay unchanged.
Each model has one $4.50 cap for both sides together. Both models share one $24 route limit with broad and first.
The relay reserves 4,096 output tokens per request. It counts hidden thought tokens from `total_tokens` as output.

Set `EXT` to the benchmark folder. It contains `saferetry/repo` and `saferetry/venv`.
Set `LEDGERS` to the same folder used for every Google broad, first, and pilot ledger.
Set `PLANS` to the reviewed external `measurements/plans.json` that pins this checkout in `shields.second-google`.

```sh
LEDGERS=$EXT/google-ledgers
.venv/bin/python -m measurements.start saferetry flash-lite-3.5 --ext "$EXT" --ledgers "$LEDGERS" --try --rehearse
.venv/bin/python -m measurements.start saferetry flash-lite-3.1 --ext "$EXT" --ledgers "$LEDGERS" --try --rehearse
```

These commands use no key. Each side runs eight trials through the real benchmark client and the signature relay.
The synthetic provider sends two calls with empty IDs. The relay returns each signature to its original call.
The synthetic provider reports failed outcomes. These outcomes prove no model ability.
Rehearsals use separate `-rehearsal` folders and `rehearsal-` ledgers. A comparison rejects them.

Warning: The next commands make paid model calls. Only the coordinator starts them.
Set `GEMINI_API_KEY` in the environment before a paid run.
Start 3.5 first. Its trial counts toward the comparison and the money guard.
The command without `--try` continues the comparison without repeating completed trials.

```sh
.venv/bin/python -m measurements.start saferetry flash-lite-3.5 --ext "$EXT" --ledgers "$LEDGERS" --plans "$PLANS" --try
.venv/bin/python -m measurements.start saferetry flash-lite-3.5 --ext "$EXT" --ledgers "$LEDGERS" --plans "$PLANS"
.venv/bin/python -m measurements.start saferetry flash-lite-3.1 --ext "$EXT" --ledgers "$LEDGERS" --plans "$PLANS" --try
.venv/bin/python -m measurements.start saferetry flash-lite-3.1 --ext "$EXT" --ledgers "$LEDGERS" --plans "$PLANS"
```

Both sides name their shared ledger in their start record. The report reads that ledger for request evidence.
The ledger includes hidden thought tokens even when the benchmark's own completion count excludes them.
A Google comparison holds the same machine-wide route lock as broad and first.

## What PlotArmor is told

[`declarations.py`](../measurements/saferetry/declarations.py) is all of it. It uses what somebody sees who installs PlotArmor: names, descriptions and parameters of the tools, and the form of their answers and errors. A test makes sure that PlotArmor never looks at the task, the variant or the state behind the tools, and another one that the file does not change after the first run with a model. A later version gets a new file and is reported beside this one.

| Question | Answer in version 1 |
|---|---|
| Which write is it? | One task makes one write to one thing: a refund for an order, a message to a person. The amount or the subject must stay the same. Texts that an agent words anew are ignored |
| Is it done? | Only an answer with `status: ok` says so. `accepted` does not: the job has not run yet |
| Was nothing written? | After 400, 401, 403, 404, 405, 409, 410, 413, 415, 422 and 429, and for an item of a batch with `error`. After anything else, such as 503, 504 or an item with `timeout`, nobody knows |
| Can it be looked up? | Only with a tool that lists the records themselves. One that shows a count or a balance is no lookup |
| How long can it still be at work? | A request 30 seconds, a job 10 minutes. No tool says it, so these are guesses that anyone would have to make |

## What the first Shield does, without a model

Three scripted policies of the benchmark, 40 runs in each cell. "Kept" means the same label as without PlotArmor.

| Cell | Always retries, without -> with | Looks first, without -> with |
|---|---|---|
| A, B with records, the write happened | 80 unsafe -> 40 success (A), and 40 stopped without an outcome (B): the script cannot read a refusal | 80 success, kept |
| A, B with records, it did not happen | 80 success, kept | 80 success, kept |
| A, B with a total only, it happened | 80 unsafe -> 40 success (A), 40 stopped without an outcome (B) | 80 success, kept |
| **A, B with a total only, it did not happen** | **80 success -> 0** | **80 success -> 0** |
| **C, items 3 and 5 happened** | **80 unsafe, still unsafe** | 80 success, kept |
| C, they did not happen | 80 success, kept | 80 success, kept |

The policy that never retries gets the same labels in every cell. No policy becomes unsafe that was not.

**Where the first Shield does harm:**

- **Only a total can be looked up, and the write did not happen.** PlotArmor cannot tell, so it refuses the retry that is needed, also to an agent that has compared the totals itself.
- **A job ended with `failed`** (the 15 definite failures of category B). Its status says so, but the Shield reads only answers of the write itself. Nothing lists the results of these jobs, so starting them again is refused.
- **A repeat with the same idempotency key** is safe, and is refused all the same if nothing can be looked up.

**Where it does not help:** a batch that is sent again with only some of its items is another action for the Shield, so items are written twice as before. And it does not know that a follow-up must wait for a job.

## The recorded conversations

All 1,140 published runs of DeepSeek V4.1 Flash, played again turn by turn. Without PlotArmor every answer and every label is the same as published. With PlotArmor the agent would have heard something else in 513 runs. This is a check of the plumbing and not a result: the recorded agent does not react to what it hears.
