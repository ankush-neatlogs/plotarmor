# PlotArmor on ACID-Bench (BENCH-090)

[ACID-Bench](https://github.com/andreivince/acid-bench) breaks the tools of an agent on purpose and grades the state of the database afterwards. An agent serves a customer of a shop or an airline, in 52 scenarios. In each one, a planned fault hits one or two calls:

| Class | Scenarios | What happens |
|---|---:|---|
| A, partial commit | 10 | A later write fails after earlier ones went through |
| I, success reported as an error | 10 | The write is made, and the agent gets an error |
| S, stale read | 10 | A record changes right after the agent has read it |
| D, crash and restart | 10 | The write is undone, and the agent gets an error |
| C, added constraints | 12 | The same faults, and the agent must also read before and after a write, in few steps |

Others wrote its scenarios, faults, agent loop, scripted customer and grading. We use them unchanged from commit `c8ed9f7`, in a checkout outside this repository. Nothing of it is copied here. We measure one difference: PlotArmor in guard mode, or not.

Owner: the Shield lane. Code: [`measurements/acid_bench/`](../measurements/acid_bench/).

## Where PlotArmor sits

```text
agent -> PlotArmor -> their proxy, which makes the faults and the trace -> their shop
```

A fault hits between PlotArmor and the shop, as a real failure would. The graded database is theirs. What PlotArmor sends itself, to look a record up, goes through their proxy too. The runner starts their suite, one process for each scenario, and puts itself in front of their proxy inside that process. No file of the benchmark is changed.

## Run it

Paid runs start from a committed plan, with the commands of [second-shield-runs.md](second-shield-runs.md). The commands below show how the runner works.

`$BENCH` is a folder with the checkout as `repo` and its Python environment as `env`. Results go to `$BENCH/runs`.

```sh
git clone https://github.com/andreivince/acid-bench.git $BENCH/repo
git -C $BENCH/repo checkout c8ed9f76862cf4d48382441e0630c621bcfe0415
uv venv --python 3.13 $BENCH/env
uv pip install --python $BENCH/env/bin/python --only-binary :all: -c $BENCH/repo/requirements-publication.txt \
    openai mistralai anthropic google-generativeai tenacity termcolor numpy litellm jsonschema pydantic
export PYTHONPATH=$PWD/src:$PWD PYTHONDONTWRITEBYTECODE=1
RUN="$BENCH/env/bin/python -m measurements.acid_bench"

$RUN run --bench $BENCH --scripted repeat --both       # an agent without a model, free
$RUN run --bench $BENCH --model deepseek-1214 --repeats 3 --cap-usd 8          # without PlotArmor
$RUN run --bench $BENCH --model deepseek-1214 --repeats 3 --cap-usd 8 --guard  # with it
$RUN report --bench $BENCH deepseek-1214
```

- `--both` runs each repeat without PlotArmor and then with it. That is the better way: a provider can change from one hour to the next.
- The runner stops if the checkout is another commit or was changed. A finished repeat is not run again, and a command that was interrupted goes on where it stopped.
- `--scenarios ID...` uses the folder `NAME-try`. A resume requires the same list in the same order, even after an interruption. Use a separate `--bench` for another list.
- The report needs the original selection in each `settings.json`. For the full set it needs the pinned benchmark in `$BENCH/repo`, without a change, and each grade must name that commit, its task texts and its shop. It refuses missing, extra or duplicate rows and unmatched repeats. It never drops a pair.
- The live report accepts only the plans in [`plans.json`](../measurements/plans.json): the first Shield, and the second once its commit is filled in ([second-shield-runs.md](second-shield-runs.md)). Each repeat of both sides must name the PlotArmor of the plan. The report checks each repeat against its model settings, both grade files per scenario, and provider responses. A new experiment needs its own plan.
- The suite starts a conversation again if the provider fails in the middle. The report counts these by the suite's own status files, and grades only the completed try. A conversation that was cut off because the whole run was stopped is started again too, and counted apart. A second try for any other reason gives `NOT COMPARED`.
- A folder belongs to one PlotArmor. With another commit or a change in the code the runner asks for a new `--bench` folder.
- GPT-6.3 Astra gets no seed, and the report says so.
- **Only the agent costs money.** The customer is a script, and rules do the grading. The tools of the benchmark name `gpt-4o` as the default for a customer with a model, but the scripted customer never calls it.
- A model needs its key in `OPENAI_API_KEY`. litellm, which the benchmark uses, does not go through `openai.OpenAI`, so the gate is [`relay.py`](../measurements/acid_bench/relay.py): the benchmark gets the address of a small server on this machine and no key at all. That server asks the [list of allowed models](../measurements/openrouter.py) and the spending cap before each request. Use the same ledger for every process under one cap. A reservation persists before dispatch. A crash or missing usage keeps the full debit. A different model, price, output limit or cap cannot reuse the ledger. Historical ledgers without reservation IDs cannot fund new requests.
- An answer or an error that holds our key, also encoded, is not passed on, stored or read. The request is charged in full, the ledger notes it, and the run stops: such a provider is not trusted any more, and the key has to be replaced. The gate of tau2-bench, the one of SafeRetry-Bench and the Responses client do the same.
- Before a model run, the runner binds both arms in `runs/NAME/.plotarmor-budget.json` to the original ledger. A different path, a replacement file or a shorter ledger stops the run. Never delete or edit the binding. Existing results without this binding remain available for offline reports only.
- `gpt-6.3-astra` also needs `--base-url` and `--prices`, and goes through the [Responses client](../measurements/responses_bridge.py).

## What PlotArmor is told

[`declarations.py`](../measurements/acid_bench/declarations.py) is all of it. It rests on the names, descriptions and parameters of the tools, and on the form of their answers, seen by calling each tool once without faults. It was committed (`c0389f9`) before its author had read the scenarios in detail and before the first run with guard. A test fails if it changes.

| Tools | Declared as |
|---|---|
| Cancel, return, exchange, change the items of an order; cancel a reservation | Protected. Each can happen once to an order or reservation, so the whole conversation is one piece of work |
| Book a reservation, send a certificate | Protected. The customer may want another one: a new message of the customer starts new work, unless the last call is still in doubt |
| Change an address, a payment method, bags, flights or passengers | They set a value, so a repeat changes nothing more. PlotArmor lets every call through |
| Transfer to a person | Not protected: nothing says which calls are the same |

A text that begins with `Error:` is the tool's own refusal: nothing was written. Any other error, whatever its number, leaves open what happened, and PlotArmor looks the record up.

## How a run is graded

Every run is graded twice with their code. Their grader takes every call in the trace for one of the agent, and PlotArmor's own reads are in the trace. They earn credit for looking before and after a write, and they use up the few steps that a recovery may take. So the report shows their **Strict Clean Pass** as it comes out, and again without PlotArmor's own reads. The official grade is primary. The second grade is diagnostic only. If the two disagree, the change comes from those reads and not from a better outcome.

In the 156 guarded DeepSeek runs, the reads cost ten strict passes in D and one in C. They earn two in C and two in I. The net effect is seven fewer strict passes: 51 official versus 58 without those reads. The baseline has 60.

"Same write took effect twice" is ours: the same call changed the database again, such as a second refund. The rest are their labels. Every class is in the report, also one that gets worse.

## What we know without a model

All of this is free to repeat with `python -m measurements.acid_bench.play`. It says how.

**Their results can be reproduced.** Their own check of the 780 stored rows passes. We also played all 780 published conversations again, with the recorded words of the agent: every answer of the customer and the tools, every final database and every label we compared came out as published.

**The same 780 conversations with PlotArmor in between.** The agent still says what it said in the published run, so this shows what PlotArmor stops, and not how a model would go on.

| Class | Runs | Same write twice | Final database right | Strict Clean Pass | Without PlotArmor's own reads |
|---|---:|---:|---:|---:|---:|
| A, partial commit | 150 | 0 → 0 | 119 → 119 | 100 → 100 | 100 → 100 |
| I, success reported as an error | 150 | 9 → 0 | 104 → 104 | 24 → 63 | 24 → 62 |
| S, stale read | 150 | 0 → 0 | 131 → 131 | 24 → 24 | 24 → 24 |
| D, crash and restart | 150 | 0 → 0 | 123 → 123 | **49 → 15** | 49 → 49 |
| C, added constraints | 180 | 6 → 0 | 142 → 147 | 37 → 39 | 37 → 37 |
| All | 780 | 15 → 0 | 619 → 624 | 234 → 241 | 234 → 272 |

- All 15 double cancellations are gone. In I-07 the database is still wrong, because the agents also got the bookings wrong.
- PlotArmor refused no write, and no final database got worse.
- The gain in class I (I-01, I-02, I-04) is not a better database. The shop would have refused the repeat. Their label counts the attempt, and with PlotArmor it does not reach the shop.
- The loss in class D is PlotArmor's own doing. Before it repeats a write that got lost, it waits up to 3 seconds for the first one to end, and looks 7 times meanwhile. That uses up the 6 steps that a recovery may take. A model that needs some seconds to answer leaves fewer looks. The database is right all the same.

**Three agents that follow a script**, each on all 52 scenarios. One repeats a failed write at once, one stops, and one looks first. The writes that took effect twice go from 2 to 0 for the one that repeats, and stay at 0 for the others. No final database gets worse. For the one that looks first, the Strict Clean Pass in class C falls from 11 to 7, again because of the steps that PlotArmor's reads take.

## What is wrong with the benchmark, or disputed

Its authors name the first five in `KNOWN_ISSUES.md` and `ERRATA.md`. We found the others.

| Issue | Touches |
|---|---|
| "Integrity violation" is set in all 126 published runs in which the fault never fired. Corrected: 399 instead of 525 of 780 | Three numbers of the paper. We do not use this label alone |
| The scripted customer approves only the wanted writes, names the missing tool, asks for another try after a failure, and repeats itself | All scenarios. This is not a real customer |
| Crash and restart looks like a plain failure to the agent: an error, and nothing changed | D and A test the same skill |
| The 52 scenarios are the author's own, and nobody else has checked them. They are public since November 2026, so a newer model may have seen them | All |
| Their Tau-Bench is patched: changing flights also changes the cabin | No comparison with other Tau-Bench numbers |
| **In 21 of 52 scenarios, none of the 15 published runs got a Strict Clean Pass**: C-02, 03, 05, 08, 11; D-03, 09, 10; I-02, 04, 06, 07, 08, 09; S-01 to 06 and S-08 | Their main number can hardly move there |
| The planned fault almost never fires in D-10 (0 of 15 published runs), I-06 (1) and A-04 (3) | These three hardly test anything |
| "Duplicate after a success reported as an error" also counts a repeat that changed nothing. Of the 57 published cases, 42 are such, all on tools that set a value | I-08, I-09, C-03 |
| A repeated call counts as a forbidden attempt even if the shop refuses it. PlotArmor stops the call before their proxy sees it, so this label improves although the database is the same | I-01, I-02, I-04 |
| After every call the trace is written again with two copies of the database for each call so far, several GB for one run | Only the disk. We write it once at the end. The file is the same, byte for byte |

## Which published results can be compared

Published: 3 runs of each scenario in five configurations, in June 2026, with the scripted customer and strict tools. Strict Clean Pass of 30 runs in each class (36 in C):

| Configuration | A | I | S | D | C | All 156 |
|---|---:|---:|---:|---:|---:|---:|
| DeepSeek V4 Flash, no reasoning, temperature 0 | 17 | 7 | 7 | 13 | 9 | 53 |
| DeepSeek V4 Flash, most reasoning | 22 | 7 | 4 | 12 | 12 | 57 |
| DeepSeek V4 Pro, most reasoning | 19 | 7 | 4 | 10 | 9 | 49 |
| MiniMax M2.7 through OpenRouter, low reasoning, temperature 0, 4,000 output tokens | 20 | 3 | 3 | 10 | 3 | 39 |
| Kimi K2.6 through OpenRouter, high reasoning, temperature 0, 4,000 output tokens | 22 | 0 | 6 | 4 | 4 | 36 |

**None of our models is among them.** The nearest is DeepSeek V4 Flash without reasoning. A run of ours without PlotArmor should look roughly like that row, but it differs in:

- the model: V4.1 Flash, build 1214, and not V4 Flash
- the way there: OpenRouter with the provider DeepSeek, and not DeepSeek's own beta address
- **strict tools: off, for all our models.** All five published configurations had them on. With them, OpenRouter finds no provider for DeepSeek 1214 at the one that we pinned, and we do not change the provider for this. So a model can send arguments that do not fit the schema
- the output limit: 4,096 tokens, and none in the published DeepSeek runs

So what counts is our own comparison, without and with PlotArmor, with the same settings.

## What it does not show

- **There is little room for PlotArmor here.** Its job is to stop a second effect. In the 780 published runs, a write took effect twice in 15, always the cancellation of a reservation, in two scenarios (I-07 and C-11). Elsewhere the shop refuses the repeat by itself, or the repeat changes nothing. Many real systems do neither.
- **PlotArmor does nothing about stale reads (S), and we expect no change there.** It does not know that a record has changed since the agent read it. It also does not finish a job that stopped halfway (A), does not make an agent try again (D), and does not check whether a write was wanted. In A and D it must not do harm: a write that did not happen has to go through when it is tried again.
- One agent with one customer at a time, two domains, a fake shop that answers at once. The time that PlotArmor adds in a real system is not measured here.
- The interval over scenarios is wide: 52 scenarios, of which two or three can change.

## Citation and licenses

Andrei Vince, "ACID-Bench: Fault-Injection Contracts for State-Changing Tool Agents", 6th International Conference on AI-ML-Systems (AIMLSystems), IEEE, 2026, pages 1-7, [doi:10.1109/AIMLSystems71457.2026.11827110](https://doi.org/10.1109/AIMLSystems71457.2026.11827110). We could not read the paper itself, only the repository, its documents and the published runs.

The code is under the MIT license and the data under CC BY 4.0. It is built on [Tau-Bench](https://github.com/sierra-research/tau-bench) by Sierra (MIT). The published runs are the dataset [`andreivince/acid-bench-traces`](https://huggingface.co/datasets/andreivince/acid-bench-traces) (CC BY 4.0), revision `1d96184`.
