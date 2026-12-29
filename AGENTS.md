# Working on PlotArmor

PlotArmor puts itself between an AI agent and its tools. Before release it breaks and tests the tools on purpose and certifies the agent. After release it records what the agent did and stops a repeated side effect. [docs/product-promise.md](docs/product-promise.md) says what it promises.

These rules apply to every agent and person who changes this repository.

## Rules that are never traded away

- **Missing evidence is never a pass.** It is `not_assessed`. Conflicting evidence is `inconclusive`.
- **No model decides a result that a rule can decide.** A result can be recomputed from the stored evidence.
- **Nothing is done until it works.** No stub marked Done, no invented result, no test that passes because a check was skipped. Say what does not work.
- **Synthetic data only.** No customer data, credentials, production systems or real payment, email or ticket systems. No code, paths or internals of other Neatlogs repositories: say in general terms what a connector needs.
- **Everybody reads every push at once.** The repository and the board are public since 29 December 2026. No key, no private address and nothing about a customer goes into a commit, a branch name, a card or a comment. A deleted line stays in the history.
- **No paid model calls by workers.** Use scripted agents and recorded responses. Only the coordinator starts live runs of the benchmark, under the cap in BENCH-083. A key is never printed, logged, committed, or written to a card or a recording.

## Work

- The [project board](https://github.com/users/ankush-neatlogs/projects/1) says what to do. Work without a card gets a card first. `python3 scripts/board.py --help` reads and moves cards. All agents share one hourly GitHub quota, so name all your cards in one command and do not use `--fresh` without need.
- A worker gets a pack of related cards in one module, and one worktree. Each module has one owner at a time. If you need a change in a module you do not own, ask for it in your handoff; do not make it.
- Status: **In Progress** when you start, **In Review** when your branch is pushed, **Blocked** with the reason in the card, **Done** with the commit SHA once it is on `main`. The coordinator sets Done.
- If a card is unnecessary or a duplicate, say why on the card. Do not build filler.
- Decide routine questions yourself and note the decision in the card or the document it concerns. Only the user decides on money, deployment, publishing, production access, licensing and turning on blocking.

## Commits

- Every change is committed. Make at least one commit per card, and start the message with the card key: `IDEM-004: persist the action claim before a write`.
- Branch from the latest `origin/main`, push your branch, and never amend, rebase or force-push what you have pushed. The coordinator merges to `main` after review and tests, then deletes the branch.
- Before each commit, run the tests of your module and `git diff --check`, and read your diff.

## Checks

```sh
uv venv --python 3.13 .venv && uv pip install -e '.[sign]'
.venv/bin/python -m unittest discover -s tests
```

After a change to a record in `src/plotarmor/schema/` or `contract.py`, run `.venv/bin/python -m plotarmor.schema schemas` and commit the files.

A server in a test binds port 0. Never send a request to a port you did not open. Stop every process you start.

## This is somebody's laptop

- At most **20 agents** work at one time, counting workers and reviewers but not the coordinator. Something heavy still runs alone. The coordinator starts a new one only when one of them has ended.
- While you work, run only the tests of your own module. Run the full suite once, before the handoff.
- **Until the demo on 30 December 2026** a worker does not run the full check before the handoff. The handoff says "full check not run" and lists what was run: the tests of the module and of every module that imports a changed one, Ruff, mypy on `src` with the extras installed, and `git diff --check`. Service and storage work also runs its Postgres and compose tests. The coordinator tests the exact merged tree before each push to `main`, for at most four branches that touch different files. A group goes to `task/land-N`, and a green run on GitHub for that commit is enough, together with what GitHub does not have, run here once: the secret scan and the checks for left-over processes. A group that touches the Shield, ToolCert or certificates, and each commit that gets a jury tag, also passes the full check here. The Shield, and TOOL-016 with BENCH-034, land alone. A branch that breaks a group is taken out and goes back to its author; nobody repairs on `main`. After the last landing before 15:00 IST, the full check and the README steps run once from a fresh clone.
- No parallel test runners, and no mutation, fuzz, simulation or load runs in the background. Something heavy runs alone, after the coordinator agrees, on at most 4 cores.
- At most one browser runs at a time across all workers. Close it when the check is done.
- Before the handoff, stop every server, browser, container and test process that you started, and check that none is left.
- A test does not depend on tight timing.

## Code

- Python 3.11 or later. The core has no dependencies outside the standard library. The service and the adapters may have them, as optional extras.
- Simple, typed and short. Add an abstraction when a second user of it exists. Comments say why, not what.
- Test behavior through the public interface, including the failure that the code exists to prevent.
- Text for users is short and plain. An error says what happened and what to do.

## Models

**Since 13:30 IST on 29 December 2026** the workers and reviewers are GPT-6.3 Astra, GPT-6.1 Sol and DeepSeek 1214. Claude is only the coordinator. Under test are DeepSeek 1214 and Claude Haiku 5.5, both through OpenRouter (decided by Ankush on 29 December 2026, about 15:17 IST), and the two Flash Lite models below. No other Claude model, and no OpenAI model.

| Model | Target | Effort | Used for |
|---|---|---|---|
| Claude Fable 5.2 | `claudeAgent-neatlogs` / `claude-fable-5-2`, never through another provider | high | The hardest and longest work: joining modules, crash safety, the benchmark runner and graders, certificates. At most two at a time |
| Claude Opus 5.6 | `claudeAgent-neatlogs` / `claude-opus-5-6` | chosen for the task | Architecture, contracts, the Shield, security, UI |
| GPT-6.3 Astra | `pi-neatlogs` / `gateway/gpt-6.3-astra` | xhigh | Faults, graders, statistics, adversarial reviews |
| GPT-6.1 Sol | `pi-neatlogs` / `gateway/gpt-6.1-sol`, or `codex` | chosen for the task | Most module work, reviews |
| DeepSeek 1214 | `pi-neatlogs` / `openrouter/deepseek/deepseek-v4.1-flash-1214` | max | Fixtures, adapters, scenarios, guides. It never reviews |

Nothing else writes, reviews or coordinates. The models under test and the decision model are named below. Reviews go to Astra or Sol through `gateway/`. Workers and reviewers go on while a benchmark run uses the same gateway. If the gateway slows down or fails, start no new ones until it recovers, and never count an error of the gateway as a result of the agent under test. Where two reviews are due, one is enough to go on, and the card says that the second is still owed.

**OpenRouter: only small models from a fixed list.** For workers, reviewers and benchmarks alike: `deepseek/deepseek-v4.1-flash-1214`, `deepseek/deepseek-v4.1-flash`, `anthropic/claude-haiku-5.5`, `qwen/qwen3.8-flash`. A Claude login is never used in place of an API key. No other model without the user's yes to that model, asked with its price and an estimate; never Gemini or an OpenAI model. The one exception is Muse Wonder (`meta/muse-wonder`, max) for reviews, and only when the gateway is down or slow: the coordinator starts it and reports the cost. It is never a model under test. The list in code is `measurements/openrouter.py`, and every benchmark that uses OpenRouter starts through it: a configuration file of somebody else may name other models.

**Two more models under test since 19:06 IST on 29 December 2026:** `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite`, straight from Google. The user wrote: "use the gemini key for experiments use the flash lite models for benchmarking". The list in code is `measurements/google.py`. Every other Gemini model stays refused, there and through OpenRouter. All runs on this key together, the decision model below included, cost at most 25 dollars, and each run has a small cap of its own. The user first set 5, then 10, and at 19:22 IST left the use of Gemini to us; the 25 is the main thread's stop against a mistake, not an amount to use up. Nothing bigger than these models, and only the coordinator and the main thread start them.

**One decision model, asked for by the user on 29 December 2026:** `gemini-decision-2`, straight from Google and not through OpenRouter, only to answer the questions of card DEC-001 about recorded, made-up runs. Only the coordinator and the main thread start such a run; no worker gets the key. It never writes, reviews or runs an agent. The Shield still decides alone about repeats; ask-before may hold a configured first write before the Shield claims it.

Only `claudeAgent-neatlogs` workers may see code or notes of other Neatlogs repositories.

## Review

- A pack is reviewed once, at an exact commit, by a fresh session that did not write it. Until the user says otherwise (29 December 2026), the reviewer may be the same model or family as the author; the card then says so. Contracts, security, tenancy, the Shield, certificates and releases get two reviewers.
- A wrong verdict, evidence that points at the wrong record, a lost or repeated side effect, a leak between tenants, or something that does not work as documented blocks the merge. Everything else becomes a card.
- Disagreements are settled by reproducing the problem.

## Handoff

At most 15 lines: cards, base and head SHA, what works now, checks run with their results, decisions made, what is still open.

The local CI-equivalent check is `scripts/check.sh`. Run `uv sync --locked --group dev --extra langgraph --extra openai-agents --extra anthropic` first to install its pinned tools and the frameworks; without them their tests are skipped. It runs the test suite, Ruff, mypy on `src`, the tracked-tree secret scan, workflow rules, the dependency audit, and the leftover process/port check.
