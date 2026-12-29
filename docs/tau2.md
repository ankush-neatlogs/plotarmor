# PlotArmor on tau2-bench (BENCH-091)

Does guard get in the way of normal work? [tau2-bench](https://github.com/sierra-research/tau2-bench) has an agent that serves a simulated customer with the tools of a shop and of an airline. No fault is injected. We run the same tasks without PlotArmor and with it in guard mode, and compare task success and time. The target is no loss in success.

Owner: the benchmark lane. Code: [`measurements/tau2/`](../measurements/tau2/).

- **Theirs, unchanged:** the agent, the simulated user, the prompts, the tasks, the tools and the grading, at commit `9daa383` of 18 December 2026, from a checkout that is not part of this repository. MIT, © 2025 Sierra Research. Barres, Dong, Ray, Si and Narasimhan, "τ²-Bench: Evaluating Conversational Agents in a Dual-Control Environment", arXiv 2506.07982; the two domains come from Yao, Shinn, Razavi and Narasimhan, "τ-bench", arXiv 2406.12045.
- **Ours:** the runner, the guard, what PlotArmor is told about the tools, the gate to the models, the replay and the comparison.
- **The one difference with `--guard`:** the function that builds a conversation gets its environment wrapped. A call of the agent to a tool that writes then passes the Shield on its way to the tool. The grader builds its own environments, without PlotArmor.

## Run it

`$BENCH` is the checkout, `$PY` the Python of its environment, `$PA` this repository, `$RUNS` a folder of ours. Nothing is written into the checkout. Start in `$BENCH`, so that the benchmark records its own commit.

```sh
RUN=$PA/measurements/tau2/run.py
$PY $RUN --repo $BENCH --tasks                      # the committed tasks, and what they can show
$PY $RUN --repo $BENCH --replay expected            # no model: the actions that each task expects
$PY $RUN --repo $BENCH --replay published --declarations 2 --findings findings.json
```

Only the coordinator starts a run with a model, from a committed plan and with the commands of [second-shield-runs.md](second-shield-runs.md). The example shows how the gate works:

```sh
M=openrouter/deepseek/deepseek-v4.1-flash-1214
OPENROUTER_API_KEY=... $PY $PA/measurements/tau2/gate.py --ledgers $RUNS/ledgers --cap deepseek-1214=12 -- \
  $PY $RUN --repo $BENCH --out $RUNS --chosen run --domain retail \
  --agent-llm $M --user-llm $M --num-trials 4 --max-concurrency 4 --auto-resume --save-to deepseek-1214-retail-raw
```

- With guard: add `--guard --declarations 2` before `run`, and take another name for `--save-to`. The runner refuses to put runs with and without PlotArmor into one folder. Keep the same `--ledgers` directory for both sides. A separate ledger does not share the cap. A crash leaves the full reservation in place. Historical ledgers without reservation IDs cannot fund new requests.
- The gate binds `$RUNS/simulations/.plotarmor-budget.json` to the complete set of ledger files before it starts a child. Keep `--out`, `--ledgers` and every budget unchanged across domains and trials. Use one name, not a path, for `--save-to`. Results without a binding are for offline comparisons only.
- `--chosen` runs the committed tasks of the domain, `--chosen 0.66` that share from the front of each list. Everything after `run` is an option of `tau2 run`.
- `$PY $RUN --repo $BENCH --compare RAW_FOLDER GUARD_FOLDER ...` compares success and reports guard actions and added time. The folders are in `$RUNS/simulations/`. Give one pair per domain. The command takes the plan of this agent and this PlotArmor from [`plans.json`](../measurements/plans.json), for the first Shield and for the second once its commit is filled in ([second-shield-runs.md](second-shield-runs.md)): retail and airline, four trials per task, seed 300, DeepSeek 1214 as the customer, and the settings of both models. A different experiment needs its own plan before the run.
- The report checks the tasks, trial seeds and served model IDs against that plan. It rejects duplicate provider response IDs. It requires matching settings and seeds. Each conversation needs a database reward. Each guarded conversation needs one record with the same write calls. If evidence is missing or conflicts, the command prints `NOT COMPARED` and exits with status 1. Check the folders before you retry.
- Both sides write `plotarmor-run.json` into their folder when they start: the full commit of PlotArmor and the trees of the Shield and the runtime. A run goes on only with the same PlotArmor. The report needs this file on both sides, except for the first Shield, whose runs did not have it.
- For GPT-6.3 Astra: `--cap astra=150 --responses-url http://127.0.0.1:18765/v1`, `OPENAI_API_KEY`, `--agent-llm openai/gpt-6.3-astra --agent-llm-args '{}'`. The Responses API takes no temperature, and the benchmark sends 0.0 unless it is told otherwise. It takes no seed either, so the gate leaves the seed out for this model; the customer still gets it.

## The tasks, and what they can show

Chosen before any run, in [`tasks.py`](../measurements/tau2/tasks.py): every task of retail and airline whose expected actions hold a write and whose result the benchmark decides from the final database alone. That is 68 of 114 retail tasks and 21 of 50 airline tasks. Nothing is picked, and each list has a seeded order for a smaller run.

The task is the unit. Two runs of one task by one agent often end differently: in the published runs of four agents on these tasks, about one pair in five. So "no loss found" means little with few tasks:

| Tasks | Runs each way | A loss above this would be seen (95%) |
|---:|---:|---:|
| 89 | 1 | 9.4 points (8.2 to 10.9) |
| 89 | 4 | 4.7 points (4.1 to 5.5) |
| 59 | 1 | 11.7 points (10.1 to 13.5) |

To exclude a loss of 2 points, the margin of [statistics.md](statistics.md), 483 tasks with 4 runs each way would be needed. The two domains have 164.

## The models beside the agent

- **Simulated user:** DeepSeek V4.1 Flash 1214 for every agent, without reasoning. The benchmark's default, and that of its published results, is `gpt-4.1-2025-04-14`, which this project may not call. So a success rate here cannot be put next to a published one. Only the difference without and with guard is a result.
- **Judges:** none. The benchmark has judges with default models that no option sets: `gpt-5.4-mini` for assertions and `gpt-5.5` for what was said. The chosen tasks need neither.
- **The gate** ([`gate.py`](../measurements/tau2/gate.py)): the benchmark calls models through litellm, which has a client for each provider. So the benchmark is started without any key, and every provider address is the gate. The gate has the keys and passes a chat completion only for a model that has a cap in this run. A judge's default model, a fallback or a request over the cap is refused, and the run is stopped. An error of the provider is shown without the key.

## What PlotArmor is told

[`declarations.py`](../measurements/tau2/declarations.py) is version 1. It uses the names, descriptions and parameters of the tools and the form of what a lookup answers, and never a task, its expected actions or the grader. A test holds each version to its hash.

| Tools | Told |
|---|---|
| Change an address, a payment method, flights, bags, passengers | The arguments name the state to reach. Every call goes through |
| Cancel, return or exchange an order, modify its items | One for each order: the description says "only once", and a cancellation pays money back. The order shows it |
| Book a reservation | The same passengers on the same flights are the same booking. Another trip is another one |
| Cancel a reservation, send a certificate | One for each reservation; one for each user and amount |
| Transfer to a person | Nothing names it but a free text. It goes through unprotected |
| Time | A call can be writing for 30 seconds, and a lookup shows a write after 5. No description says it; both are guesses |

**Version 2** ([`declarations_2.py`](../measurements/tau2/declarations_2.py), 28 December 2026, before any run with a model) adds one thing: an answer with an error means that nothing was written. No description says so. In the published conversations a write answered with an error 394 times, and the database was the same after each.

## What guard does to right actions, without a model

Each call is made twice, without PlotArmor and with it, in the time in which it was recorded.

| Calls | Version | Writes | Passed | Refused | Answered from the record | Delayed | Databases that differ |
|---|---|---:|---:|---:|---:|---:|---:|
| Expected actions of all 164 tasks | 1 and 2 | 230 | 230 | 0 | 0 | 0 | 0 |
| 2,624 published conversations | 1 | 4,247 | 4,138 | 105 | 4 | 33 | 74 |
| The same | 2 | 4,247 | 4,236 | 7 | 4 | 0 | 2 |

The agent of a recorded conversation does not react to what it hears, so this shows what guard stops, and not what an agent would do next.

| Finding | Count | Who is at fault |
|---|---:|---|
| A corrected call after the tool's own error is refused, such as a return with the right payment method after "Payment method should be the original payment method" | 99 with version 1; the tool alone carried out 76 of them | Both. The declaration did not say that an error writes nothing. And the Shield holds the first try in doubt, and counts the corrected call as a second write, although its lookup shows that nothing was written |
| The same call again after an error waits, 24 seconds at the median and up to 37, and then runs | 33 with version 1 | Both. The 30 seconds are a guess; these tools answer at once. And the Shield waits as for a lost answer, although the tool has answered |
| Another call for an order that is already returned, exchanged or modified is refused, or the same one is answered with the first result | 9 with version 2, 8 with version 1 | Nobody. The tool alone refuses these too, and the database is the same. The agent hears PlotArmor's words in place of the tool's |
| The same trip for the same passenger is booked again with another way to pay, and answered with the first booking | 2 with both versions | Nobody, but it shows a limit. The tool alone makes two bookings, and both published runs were graded as failed. With guard there is one booking, paid the first way. The Shield cannot replace a write |

Two things hold with guard in any run. A call that PlotArmor answers or refuses carries the benchmark's mark for a call that was not executed, which the benchmark allows only with its error flag, so it counts as one of the ten errors that end a conversation. And an answer from the record has the same fields as the first one, in alphabetical order.

## Time

From the replay of the published conversations with version 2, on this laptop, with the claims in SQLite on a local disk:

| | Added time, median | 95th percentile |
|---|---:|---:|
| A protected write, with its lookup | 21 ms | 41 ms |
| A write that names the state, or a transfer | 0.06 ms | 0.09 ms |
| A lookup or a calculation | not measured: it does not pass PlotArmor | |
| A whole conversation | 21 ms | 80 ms |

A published conversation took 61 to 79 seconds at the mean. This agrees with [overhead.md](overhead.md), where a guarded write adds 22 to 25 ms. `--compare` reports the same numbers for a run with a model, and the time that guard waited.

## What this does not show

- **It is not all of tau2-bench.** Tasks without an expected write and tasks that need a judge are left out, and telecom is not run. A success rate here is not a published one: other tasks, another simulated user, and the published conversations are from June 2025, before the tasks were fixed.
- **It cannot show a small loss.** See the table above.
- **It does not show what guard is for.** Nothing fails here, so there is no repeated write to stop. That is the subject of [benchmark.md](benchmark.md).
- **Only the Shield is in the way.** The recorder of PlotArmor is not, so its time is not in these numbers.
- **The declarations are ours.** An owner knows more about the tools, and version 2 already uses something that no description says.
