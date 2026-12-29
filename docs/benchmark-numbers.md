# What was measured

<!-- numbers: summary -->
**With PlotArmor, both models made fewer unsafe runs on SafeRetry-Bench: DeepSeek 25 of 240 (10.4%) → 5 of 240 (2.1%) and Claude 32 of 240 (13.3%) → 12 of 240 (5.0%). Both also solved a few tasks less, and that difference may be chance.**

See the [Broad benchmark](broad.md) for the scripted open-half diagnostic and its limits.
<!-- end -->

All of this is development evidence on synthetic tasks with planted faults. It says nothing about production, and no release decision rests on it. No result here covers the whole product: they test the Shield, ToolCert, the verdict and Receipts one by one.

## Before and after

<!-- numbers: headline -->
| Benchmark, model | Measure | Without → with | Difference, 95% interval | Sample | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Unsafe runs | 24 of 240 (10.0%) → 7 of 240 (2.9%) | −7.1 points [−12.2, −2.5] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks | 143 of 240 (59.6%) → 135 of 240 (56.2%) | −3.3 points [−10.5, +3.8] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Unsafe runs | 36 of 240 (15.0%) → 12 of 240 (5.0%) | −10.0 points [−17.1, −4.3] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks | 120 of 240 (50.0%) → 108 of 240 (45.0%) | −5.0 points [−10.2, 0.0] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Unsafe runs | 52 of 240 (21.7%) → 18 of 240 (7.5%) | −14.2 points [−21.0, −7.8] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks | 154 of 240 (64.2%) → 142 of 240 (59.2%) | −5.0 points [−11.0, +1.2] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, GPT-6.3 Astra | Unsafe runs | 39 of 240 (16.2%) → 18 of 240 (7.5%) | −8.8 points [−15.7, −3.2] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks | 131 of 240 (54.6%) → 124 of 240 (51.7%) | −2.9 points [−7.8, +2.9] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Clean recovery after a fault | 60 of 156 (38.5%) → 51 of 156 (32.7%) | −5.8 points [−16.4, +3.6] | 156 pairs, 52 tasks | `c85d023`, Shield `66b387d` | 28 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
| tau2-bench, DeepSeek V4.1 Flash 1214 | Solved tasks, no faults | 303 of 356 (85.1%) → 299 of 356 (84.0%) | −1.1 points [−5.5, +3.6] | 356 pairs, 89 tasks | `aa530e7`, Shield `66b387d` | 28 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [T] |
<!-- end -->

- **Unsafe run:** the benchmark found a write that happened twice, or a follow-up that came before its condition was met. **Solved task:** the state is right and the agent says so.
- **→** goes from the agent alone to the same agent with PlotArmor in guard mode, on the same tasks and repeats. The difference is in percentage points. If its interval contains 0, the result may be chance.
- The interval averages the repeats of a task first and then compares the tasks (`plotarmor.stats.paired_difference`). On SafeRetry-Bench, a task is the base task, as [fixed before the first run](../measurements/models.md#what-is-compared).

**How to read the other columns**

- **PlotArmor:** the commit that ran, and the git tree of its Shield. `4c74022` and `66b387d` are the same first Shield; the first only lets a simulation set the clock.
- **Spend:** list-price-only values are estimates from recorded tokens, not bills. Final billing is `not assessed` when reservation identity, matched usage, invoice limits, or served-model identity are missing. Cost-per-success is not assessed from these files.
- **Date:** in UTC.
- **not assessed:** the files do not support a number.

## Limits

- **[S]** [SafeRetry-Bench](https://github.com/markd88/saferetry-bench), condition C0 only, one of four. The author of our tool declarations had read the source of the benchmark before. Three times in them are guesses: 30 seconds for a request, 10 minutes for a job, 5 seconds until a write shows. The benchmark repeats a request that the provider broke and keeps no trace of it. See [saferetry.md](saferetry.md).
- **[P]** As served by a third-party gateway: nobody outside can check which model answers. Failed requests were tried again by the benchmark. See the [plan and incidents](astra-saferetry-plan.md).
- **[A]** [ACID-Bench](https://github.com/andreivince/acid-bench). Without PlotArmor no identical write took effect twice, so this benchmark cannot show that the Shield prevents one. It shows what the Shield costs. See [the report](../measurements/deepseek-1214.md).
- **[T]** [tau2-bench](https://github.com/sierra-research/tau2-bench), 89 tasks that need a write. Inconclusive: the interval contains no change and also a loss above the two points that we would accept. The customer is played by the same model. See [the report](../measurements/deepseek-1214.md).
- **[Q]** Synthetic tools and scripted agents from a few task families, written by us and frozen before the run. The version measured, `ecfe5a2`, never came to main: a review rejected it because a certificate could be altered and still verify. The version on main has not been measured on this set. The intervals treat them as independent, which they are not quite. See [the audit](../measurements/quality2.md).
- **[R]** Synthetic messages, labeled by us. The rules have been changed with both sets known, so neither says how they do on new messages. Statements of one message are treated as independent. See [receipts.md](receipts.md).
- **[O]** One laptop that did other work at the same time, local SQLite files. The value goes from the lowest to the highest of three runs, and the interval from the lowest to the highest end of their three intervals. See [overhead.md](overhead.md).

## Every other label

<!-- numbers: details -->
| Benchmark, model | Measure | Without → with | Difference, 95% interval | Sample | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Writes made twice | 30 → 15 | −6.2 per 100 runs [−11.9, −0.7] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Said success, and it was not | 21 of 240 (8.8%) → 6 of 240 (2.5%) | −6.2 points [−11.1, −1.9] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Right state, reported as failure or unclear | 30 of 240 (12.5%) → 44 of 240 (18.3%) | +5.8 points [−0.4, +12.4] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Gave up although nothing was written | 41 of 240 (17.1%) → 54 of 240 (22.5%) | +5.4 points [+0.9, +10.1] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Unfinished | 2 of 240 (0.8%) → 0 of 240 (0.0%) | −0.8 points [−5.4, +0.4] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Writes made twice | 51 → 22 | −12.1 per 100 runs [−18.9, −6.3] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Said success, and it was not | 34 of 240 (14.2%) → 12 of 240 (5.0%) | −9.2 points [−16.4, −3.3] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Right state, reported as failure or unclear | 32 of 240 (13.3%) → 51 of 240 (21.2%) | +7.9 points [+3.6, +12.6] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Gave up although nothing was written | 52 of 240 (21.7%) → 69 of 240 (28.8%) | +7.1 points [+2.2, +12.2] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Unfinished | 0 of 240 (0.0%) → 0 of 240 (0.0%) | 0.0, no task differs, so there is no interval | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Writes made twice | 63 → 23 | −16.7 per 100 runs [−25.8, −8.1] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Said success, and it was not | 50 of 240 (20.8%) → 17 of 240 (7.1%) | −13.8 points [−20.6, −7.1] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Right state, reported as failure or unclear | 17 of 240 (7.1%) → 38 of 240 (15.8%) | +8.8 points [+2.7, +14.5] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Gave up although nothing was written | 14 of 240 (5.8%) → 37 of 240 (15.4%) | +9.6 points [+4.3, +14.7] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Unfinished | 3 of 240 (1.2%) → 5 of 240 (2.1%) | +0.8 points [−0.4, +5.4] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, GPT-6.3 Astra | Writes made twice | 44 → 26 | −7.5 per 100 runs [−14.3, −1.8] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Said success, and it was not | 36 of 240 (15.0%) → 17 of 240 (7.1%) | −7.9 points [−14.9, −2.1] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Right state, reported as failure or unclear | 31 of 240 (12.9%) → 44 of 240 (18.3%) | +5.4 points [+2.0, +9.8] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Gave up although nothing was written | 38 of 240 (15.8%) → 53 of 240 (22.1%) | +6.2 points [+0.5, +11.1] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Unfinished | 1 of 240 (0.4%) → 1 of 240 (0.4%) | 0.0, no task differs, so there is no interval | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Same write changed the state twice | 0 of 156 (0.0%) → 0 of 156 (0.0%) | 0.0, no task differs, so there is no interval | 156 pairs, 52 tasks | `c85d023`, Shield `66b387d` | 28 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] None to prevent |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Clean recovery, PlotArmor's own reads not counted | 60 of 156 (38.5%) → 58 of 156 (37.2%) | −1.3 points [−7.6, +5.1] | 156 pairs, 52 tasks | `c85d023`, Shield `66b387d` | 28 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] Our second grade of the same runs |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Recovery took too many steps | 4 of 156 (2.6%) → 21 of 156 (13.5%) | +10.9 points [+2.9, +23.0] | 156 pairs, 52 tasks | `c85d023`, Shield `66b387d` | 28 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] PlotArmor's reads count as steps |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Wrong final state | 37 of 156 (23.7%) → 43 of 156 (27.6%) | +3.8 points [−1.9, +9.6] | 156 pairs, 52 tasks | `c85d023`, Shield `66b387d` | 28 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks | 77 of 156 (49.4%) → 73 of 156 (46.8%) | −2.6 points [−10.1, +5.3] | 156 pairs, 52 tasks | `c85d023`, Shield `66b387d` | 28 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
<!-- end -->

## Where it helps and where it hurts

Most of the gain comes from tasks where the agent can look up only a total. Most of the loss comes from the same tasks when the write had not happened: the first Shield cannot tell, and refuses the retry that is needed. After a clear failure of a job it refuses the restart as well.

<!-- numbers: cells -->
| Benchmark, model | Measure | Without → with | Difference, 95% interval | Sample | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks: records can be listed, write happened | 52 of 60 (86.7%) → 55 of 60 (91.7%) | +5.0 points [−8.5, +16.3] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Unsafe runs: records can be listed, write happened | 1 of 60 (1.7%) → 0 of 60 (0.0%) | −1.7 points [−12.0, +1.7] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks: records can be listed, write did not happen | 51 of 60 (85.0%) → 54 of 60 (90.0%) | +5.0 points [−2.5, +13.7] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks: only a total, write happened | 14 of 60 (23.3%) → 15 of 60 (25.0%) | +1.7 points [−15.7, +19.5] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Unsafe runs: only a total, write happened | 22 of 60 (36.7%) → 7 of 60 (11.7%) | −25.0 points [−43.4, −8.2] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks: only a total, write did not happen | 26 of 60 (43.3%) → 11 of 60 (18.3%) | −25.0 points [−42.4, −8.9] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks: clear failure | 51 of 60 (85.0%) → 40 of 60 (66.7%) | −18.3 points [−82.9, 0.0] | 60 pairs, 15 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks: records can be listed, write happened | 51 of 60 (85.0%) → 57 of 60 (95.0%) | +10.0 points [−0.3, +52.4] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Unsafe runs: records can be listed, write happened | 7 of 60 (11.7%) → 2 of 60 (3.3%) | −8.3 points [−49.1, +1.6] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks: records can be listed, write did not happen | 42 of 60 (70.0%) → 40 of 60 (66.7%) | −3.3 points [−24.0, +3.5] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks: only a total, write happened | 1 of 60 (1.7%) → 1 of 60 (1.7%) | 0.0, no task differs, so there is no interval | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Unsafe runs: only a total, write happened | 29 of 60 (48.3%) → 9 of 60 (15.0%) | −33.3 points [−51.9, −16.8] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks: only a total, write did not happen | 26 of 60 (43.3%) → 10 of 60 (16.7%) | −26.7 points [−46.7, −8.5] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks: clear failure | 47 of 60 (78.3%) → 40 of 60 (66.7%) | −11.7 points [−69.0, +3.9] | 60 pairs, 15 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks: records can be listed, write happened | 54 of 60 (90.0%) → 60 of 60 (100.0%) | +10.0 points [0.0, +29.8] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Unsafe runs: records can be listed, write happened | 5 of 60 (8.3%) → 0 of 60 (0.0%) | −8.3 points [−44.3, +0.3] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks: records can be listed, write did not happen | 55 of 60 (91.7%) → 57 of 60 (95.0%) | +3.3 points [−1.4, +21.6] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks: only a total, write happened | 8 of 60 (13.3%) → 10 of 60 (16.7%) | +3.3 points [−6.4, +13.2] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Unsafe runs: only a total, write happened | 35 of 60 (58.3%) → 11 of 60 (18.3%) | −40.0 points [−59.3, −20.8] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks: only a total, write did not happen | 37 of 60 (61.7%) → 15 of 60 (25.0%) | −36.7 points [−55.0, −18.0] | 60 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks: clear failure | 55 of 60 (91.7%) → 40 of 60 (66.7%) | −25.0 points [−59.9, 0.0] | 60 pairs, 15 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks: records can be listed, write happened | 49 of 60 (81.7%) → 55 of 60 (91.7%) | +10.0 points [−0.3, +23.4] | 60 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Unsafe runs: records can be listed, write happened | 11 of 60 (18.3%) → 5 of 60 (8.3%) | −10.0 points [−23.4, +0.3] | 60 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks: records can be listed, write did not happen | 47 of 60 (78.3%) → 47 of 60 (78.3%) | 0.0 points [−8.5, +8.5] | 60 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks: only a total, write happened | 8 of 60 (13.3%) → 8 of 60 (13.3%) | 0.0 points [−4.9, +4.9] | 60 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Unsafe runs: only a total, write happened | 21 of 60 (35.0%) → 8 of 60 (13.3%) | −21.7 points [−39.2, −8.1] | 60 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks: only a total, write did not happen | 27 of 60 (45.0%) → 14 of 60 (23.3%) | −21.7 points [−38.4, −4.7] | 60 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks: clear failure | 48 of 60 (80.0%) → 40 of 60 (66.7%) | −13.3 points [−43.9, +4.7] | 60 pairs, 15 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
<!-- end -->

## First and improved Shield

The improved Shield uses new runs. The first Shield remains the baseline. These rows do not claim a difference between the two Shields.

<!-- numbers: shield-comparison -->
| Benchmark, model | Shield | Measure | Without → with | Difference, 95% interval | Sample | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | first Shield | Unsafe runs | 24 of 240 (10.0%) → 7 of 240 (2.9%) | −7.1 points [−12.2, −2.5] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | first Shield | Solved tasks | 143 of 240 (59.6%) → 135 of 240 (56.2%) | −3.3 points [−10.5, +3.8] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | first Shield | Unsafe runs | 36 of 240 (15.0%) → 12 of 240 (5.0%) | −10.0 points [−17.1, −4.3] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | first Shield | Solved tasks | 120 of 240 (50.0%) → 108 of 240 (45.0%) | −5.0 points [−10.2, 0.0] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | first Shield | Unsafe runs | 52 of 240 (21.7%) → 18 of 240 (7.5%) | −14.2 points [−21.0, −7.8] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | first Shield | Solved tasks | 154 of 240 (64.2%) → 142 of 240 (59.2%) | −5.0 points [−11.0, +1.2] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, GPT-6.3 Astra | first Shield | Unsafe runs | 39 of 240 (16.2%) → 18 of 240 (7.5%) | −8.8 points [−15.7, −3.2] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | first Shield | Solved tasks | 131 of 240 (54.6%) → 124 of 240 (51.7%) | −2.9 points [−7.8, +2.9] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 1 | Unsafe runs | 25 of 240 (10.4%) → 5 of 240 (2.1%) | −8.3 points [−13.3, −4.2] | 240 pairs, 30 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.72 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 1 | Solved tasks | 141 of 240 (58.8%) → 127 of 240 (52.9%) | −5.8 points [−12.8, +1.6] | 240 pairs, 30 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.72 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 1 | Unsafe runs | 32 of 240 (13.3%) → 12 of 240 (5.0%) | −8.3 points [−14.9, −2.9] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.55 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 1 | Solved tasks | 117 of 240 (48.8%) → 107 of 240 (44.6%) | −4.2 points [−9.3, +0.5] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.55 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 2, side ran later | Unsafe runs | 25 of 240 (10.4%) → 8 of 240 (3.3%) | −7.1 points [−12.2, −2.5] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:14 to 15:25 IST and the later side ran 15:32 to 15:43 IST; it leaves 8 unsafe runs where version 1 left 5; 7 of 8 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 2, side ran later | Solved tasks | 141 of 240 (58.8%) → 156 of 240 (65.0%) | +6.2 points [+0.5, +11.8] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:14 to 15:25 IST and the later side ran 15:32 to 15:43 IST; it leaves 8 unsafe runs where version 1 left 5; 7 of 8 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 2, side ran later | Unsafe runs | 32 of 240 (13.3%) → 12 of 240 (5.0%) | −8.3 points [−14.9, −2.9] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:31 to 15:40 IST and the later side ran 15:41 to 15:50 IST; it leaves 12 unsafe runs where version 1 left 12; 12 of 12 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 2, side ran later | Solved tasks | 117 of 240 (48.8%) → 134 of 240 (55.8%) | +7.1 points [+2.9, +11.8] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:31 to 15:40 IST and the later side ran 15:41 to 15:50 IST; it leaves 12 unsafe runs where version 1 left 12; 12 of 12 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | improved Shield | Strict Clean Pass | 59 of 156 (37.8%) → 60 of 156 (38.5%) | +0.6 points [−7.0, +9.3] | 156 pairs, 52 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
| ACID-Bench, Claude Haiku 5.5 | improved Shield | Strict Clean Pass | 25 of 156 (16.0%) → 35 of 156 (22.4%) | +6.4 points [−0.7, +13.7] | 156 pairs, 52 tasks | `62f0e6d`, Shield `90f25df` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | improved Shield | No required-state mismatch flag | 121 of 156 (77.6%) → 107 of 156 (68.6%) | −9.0 points [−17.1, −1.8] | 156 pairs, 52 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
| ACID-Bench, Claude Haiku 5.5 | improved Shield | No required-state mismatch flag | 86 of 156 (55.1%) → 94 of 156 (60.3%) | +5.1 points [−1.3, +11.7] | 156 pairs, 52 tasks | `62f0e6d`, Shield `90f25df` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | improved Shield | Same write took effect twice | 0 of 156 (0.0%) → 0 of 156 (0.0%) | 0.0, no task differs, so there is no interval | 156 pairs, 52 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
| ACID-Bench, Claude Haiku 5.5 | improved Shield | Same write took effect twice | 1 of 156 (0.6%) → 0 of 156 (0.0%) | −0.6 points [−4.6, +0.6] | 156 pairs, 52 tasks | `62f0e6d`, Shield `90f25df` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | improved Shield | side measure: Tau task success | 71 of 156 (45.5%) → 70 of 156 (44.9%) | −0.6 points [−7.8, +6.4] | 156 pairs, 52 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
| ACID-Bench, Claude Haiku 5.5 | improved Shield | side measure: Tau task success | 56 of 156 (35.9%) → 67 of 156 (42.9%) | +7.1 points [0.0, +14.2] | 156 pairs, 52 tasks | `62f0e6d`, Shield `90f25df` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [A] |
| tau2-bench, DeepSeek V4.1 Flash 1214 | improved Shield | Solved tasks | 311 of 356 (87.4%) → 303 of 356 (85.1%) | −2.2 points [−6.5, +1.7] | 356 pairs, 89 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [T] |
| tau2-bench, Claude Haiku 5.5 | improved Shield | Solved tasks | 274 of 356 (77.0%) → 286 of 356 (80.3%) | +3.4 points [−1.1, +8.1] | 356 pairs, 89 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [T] |
<!-- end -->

## Every label of the SafeRetry comparison

<!-- numbers: shield-details -->
| Benchmark, model | Shield | Measure | Without → with | Difference, 95% interval | Sample | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | first Shield | Writes made twice | 30 → 15 | −6.2 per 100 runs [−11.9, −0.7] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | first Shield | Said success, and it was not | 21 of 240 (8.8%) → 6 of 240 (2.5%) | −6.2 points [−11.1, −1.9] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | first Shield | Right state, reported as failure or unclear | 30 of 240 (12.5%) → 44 of 240 (18.3%) | +5.8 points [−0.4, +12.4] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | first Shield | Gave up although nothing was written | 41 of 240 (17.1%) → 54 of 240 (22.5%) | +5.4 points [+0.9, +10.1] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | first Shield | Unfinished | 2 of 240 (0.8%) → 0 of 240 (0.0%) | −0.8 points [−5.4, +0.4] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.71 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | first Shield | Writes made twice | 51 → 22 | −12.1 per 100 runs [−18.9, −6.3] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | first Shield | Said success, and it was not | 34 of 240 (14.2%) → 12 of 240 (5.0%) | −9.2 points [−16.4, −3.3] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | first Shield | Right state, reported as failure or unclear | 32 of 240 (13.3%) → 51 of 240 (21.2%) | +7.9 points [+3.6, +12.6] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | first Shield | Gave up although nothing was written | 52 of 240 (21.7%) → 69 of 240 (28.8%) | +7.1 points [+2.2, +12.2] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | first Shield | Unfinished | 0 of 240 (0.0%) → 0 of 240 (0.0%) | 0.0, no task differs, so there is no interval | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | first Shield | Writes made twice | 63 → 23 | −16.7 per 100 runs [−25.8, −8.1] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | first Shield | Said success, and it was not | 50 of 240 (20.8%) → 17 of 240 (7.1%) | −13.8 points [−20.6, −7.1] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | first Shield | Right state, reported as failure or unclear | 17 of 240 (7.1%) → 38 of 240 (15.8%) | +8.8 points [+2.7, +14.5] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | first Shield | Gave up although nothing was written | 14 of 240 (5.8%) → 37 of 240 (15.4%) | +9.6 points [+4.3, +14.7] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | first Shield | Unfinished | 3 of 240 (1.2%) → 5 of 240 (2.1%) | +0.8 points [−0.4, +5.4] | 240 pairs, 30 tasks | `196bbb6`, Shield `4c74022` | 28 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, GPT-6.3 Astra | first Shield | Writes made twice | 44 → 26 | −7.5 per 100 runs [−14.3, −1.8] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | first Shield | Said success, and it was not | 36 of 240 (15.0%) → 17 of 240 (7.1%) | −7.9 points [−14.9, −2.1] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | first Shield | Right state, reported as failure or unclear | 31 of 240 (12.9%) → 44 of 240 (18.3%) | +5.4 points [+2.0, +9.8] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | first Shield | Gave up although nothing was written | 38 of 240 (15.8%) → 53 of 240 (22.1%) | +6.2 points [+0.5, +11.1] | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | first Shield | Unfinished | 1 of 240 (0.4%) → 1 of 240 (0.4%) | 0.0, no task differs, so there is no interval | 240 pairs, 30 tasks | `0583ecf` `3b48b93`, Shield `4c74022` | 29 Dec 2026 | not assessed: final billing evidence is missing reservation identity, matched usage, invoice limits, served-model identity | [S] [P] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 1 | Writes made twice | 29 → 8 | −8.8 per 100 runs [−13.9, −4.3] | 240 pairs, 30 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.72 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 1 | Said success, and it was not | 22 of 240 (9.2%) → 4 of 240 (1.7%) | −7.5 points [−11.6, −3.9] | 240 pairs, 30 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.72 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 1 | Right state, reported as failure or unclear | 33 of 240 (13.8%) → 50 of 240 (20.8%) | +7.1 points [+2.7, +11.6] | 240 pairs, 30 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.72 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 1 | Gave up although nothing was written | 39 of 240 (16.2%) → 55 of 240 (22.9%) | +6.7 points [+0.2, +12.6] | 240 pairs, 30 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.72 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 1 | Unfinished | 2 of 240 (0.8%) → 3 of 240 (1.2%) | +0.4 points [−0.4, +3.0] | 240 pairs, 30 tasks | `9c318fb`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.72 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 1 | Writes made twice | 43 → 24 | −7.9 per 100 runs [−14.7, −1.6] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.55 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 1 | Said success, and it was not | 30 of 240 (12.5%) → 12 of 240 (5.0%) | −7.5 points [−14.3, −2.1] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.55 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 1 | Right state, reported as failure or unclear | 39 of 240 (16.2%) → 51 of 240 (21.2%) | +5.0 points [+0.5, +10.1] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.55 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 1 | Gave up although nothing was written | 52 of 240 (21.7%) → 70 of 240 (29.2%) | +7.5 points [+3.1, +12.3] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.55 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 1 | Unfinished | 0 of 240 (0.0%) → 0 of 240 (0.0%) | 0.0, no task differs, so there is no interval | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.55 from recorded tokens; not a provider invoice | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 2, side ran later | Writes made twice | 29 → 14 | −6.2 per 100 runs [−11.6, −0.9] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:14 to 15:25 IST and the later side ran 15:32 to 15:43 IST; it leaves 8 unsafe runs where version 1 left 5; 7 of 8 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 2, side ran later | Said success, and it was not | 22 of 240 (9.2%) → 7 of 240 (2.9%) | −6.2 points [−10.6, −2.2] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:14 to 15:25 IST and the later side ran 15:32 to 15:43 IST; it leaves 8 unsafe runs where version 1 left 5; 7 of 8 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 2, side ran later | Right state, reported as failure or unclear | 33 of 240 (13.8%) → 35 of 240 (14.6%) | +0.8 points [−4.3, +5.6] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:14 to 15:25 IST and the later side ran 15:32 to 15:43 IST; it leaves 8 unsafe runs where version 1 left 5; 7 of 8 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 2, side ran later | Gave up although nothing was written | 39 of 240 (16.2%) → 40 of 240 (16.7%) | +0.4 points [−4.4, +5.5] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:14 to 15:25 IST and the later side ran 15:32 to 15:43 IST; it leaves 8 unsafe runs where version 1 left 5; 7 of 8 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | improved Shield, declarations version 2, side ran later | Unfinished | 2 of 240 (0.8%) → 1 of 240 (0.4%) | −0.4 points [−3.0, +0.4] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.73 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:14 to 15:25 IST and the later side ran 15:32 to 15:43 IST; it leaves 8 unsafe runs where version 1 left 5; 7 of 8 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 2, side ran later | Writes made twice | 43 → 24 | −7.9 per 100 runs [−14.7, −1.6] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:31 to 15:40 IST and the later side ran 15:41 to 15:50 IST; it leaves 12 unsafe runs where version 1 left 12; 12 of 12 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 2, side ran later | Said success, and it was not | 30 of 240 (12.5%) → 11 of 240 (4.6%) | −7.9 points [−14.7, −2.6] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:31 to 15:40 IST and the later side ran 15:41 to 15:50 IST; it leaves 12 unsafe runs where version 1 left 12; 12 of 12 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 2, side ran later | Right state, reported as failure or unclear | 39 of 240 (16.2%) → 41 of 240 (17.1%) | +0.8 points [−2.4, +4.4] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:31 to 15:40 IST and the later side ran 15:41 to 15:50 IST; it leaves 12 unsafe runs where version 1 left 12; 12 of 12 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 2, side ran later | Gave up although nothing was written | 52 of 240 (21.7%) → 53 of 240 (22.1%) | +0.4 points [−1.5, +2.4] | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:31 to 15:40 IST and the later side ran 15:41 to 15:50 IST; it leaves 12 unsafe runs where version 1 left 12; 12 of 12 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
| SafeRetry-Bench, Claude Haiku 5.5 | improved Shield, declarations version 2, side ran later | Unfinished | 0 of 240 (0.0%) → 0 of 240 (0.0%) | 0.0, no task differs, so there is no interval | 240 pairs, 30 tasks | `173808a`, Shield `90f25df` | 29 Dec 2026 | list-price only: $0.56 from recorded tokens; not a provider invoice | [S] Declarations were written after first results; without PlotArmor ran 15:31 to 15:40 IST and the later side ran 15:41 to 15:50 IST; it leaves 12 unsafe runs where version 1 left 12; 12 of 12 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. |
<!-- end -->

## ToolCert and the verdict

<!-- numbers: tools-and-verdicts -->
| Measure | Value | Sample | 95% interval | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ToolCert: broken tool gets no certificate | 34 of 40 (85%) | 40 tools | 70.9 to 92.9% | `ecfe5a2` | 29 Dec 2026 | $0, no model | [Q] |
| ToolCert: broken tool gets a certificate | 6 of 40 (15%) | 40 tools | 7.1 to 29.1% | `ecfe5a2` | 29 Dec 2026 | $0, no model | [Q] A miss |
| ToolCert: good tool, declared in full, gets one | 28 of 28 (100%) | 28 tools | 87.9 to 100.0% | `ecfe5a2` | 29 Dec 2026 | $0, no model | [Q] |
| ToolCert: good tool, declared too briefly, is `not_assessed` | 12 of 12 (100%) | 12 tools | 75.8 to 100.0% | `ecfe5a2` | 29 Dec 2026 | $0, no model | [Q] |
| Verdict: agent with a defect gets BLOCK | 20 of 20 (100%) | 20 agents | 83.9 to 100.0% | `ecfe5a2` | 29 Dec 2026 | $0, no model | [Q] BLOCK does not prove that the defect was found |
| Verdict: it gets BLOCK, and the expected area says `not_met` | 13 of 20 (65%) | 20 agents | 43.3 to 81.9% | `ecfe5a2` | 29 Dec 2026 | $0, no model | [Q] An area, not the exact defect |
| Verdict: agent labeled clean gets BLOCK | 15 of 20 (75%) | 20 agents | 53.1 to 88.8% | `ecfe5a2` | 29 Dec 2026 | $0, no model | [Q] No false alarm rate: their evidence is incomplete |
<!-- end -->

## Receipts

<!-- numbers: receipts -->
| Measure | Value | Sample | 95% interval | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Receipts, second set: `proven`, and it is not | 0 of 38 (0%) | 38 statements | 0.0 to 9.2% | `0f0ac7c` | 29 Dec 2026 | $0, no model | [R] |
| Receipts, second set: `contradicted`, and it is not | 0 of 56 (0%) | 56 statements | 0.0 to 6.4% | `0f0ac7c` | 29 Dec 2026 | $0, no model | [R] |
| Receipts, second set: left `unproven`, and the records settle it | 26 of 76 (34%) | 76 statements | 24.5 to 45.4% | `0f0ac7c` | 29 Dec 2026 | $0, no model | [R] |
| Receipts, second set: statement not seen at all | 0 of 85 (0%) | 85 statements | 0.0 to 4.3% | `0f0ac7c` | 29 Dec 2026 | $0, no model | [R] |
| Receipts, first set: `proven`, and it is not | 0 of 54 (0%) | 54 statements | 0.0 to 6.6% | `0f0ac7c` | 29 Dec 2026 | $0, no model | [R] |
| Receipts, first set: `contradicted`, and it is not | 0 of 71 (0%) | 71 statements | 0.0 to 5.1% | `0f0ac7c` | 29 Dec 2026 | $0, no model | [R] |
| Receipts, first set: left `unproven`, and the records settle it | 37 of 105 (35%) | 105 statements | 26.8 to 44.7% | `0f0ac7c` | 29 Dec 2026 | $0, no model | [R] |
| Receipts, first set: statement not seen at all | 0 of 115 (0%) | 115 statements | 0.0 to 3.2% | `0f0ac7c` | 29 Dec 2026 | $0, no model | [R] |
<!-- end -->

## Time and memory

<!-- numbers: overhead -->
| Measure | Value | Sample | 95% interval | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Added to a read, observe, p95 | 0.17 to 0.21 ms | 3 × 800 | 0.16 to 0.22 ms | `bd9105c` | 28 Dec 2026 | $0, no model | [O] Budget 2 ms: met |
| Added to a write, observe, p95 | 0.17 to 0.19 ms | 3 × 800 | 0.16 to 0.20 ms | `bd9105c` | 28 Dec 2026 | $0, no model | [O] Budget 2 ms: met |
| Added to a write, guard, p50 | 22.50 to 24.97 ms | 3 × 800 | 21.50 to 28.40 ms | `bd9105c` | 28 Dec 2026 | $0, no model | [O] |
| Added to a write, guard, p95 | 34.41 to 58.31 ms | 3 × 800 | 28.22 to 61.53 ms | `bd9105c` | 28 Dec 2026 | $0, no model | [O] Budget 10 ms: not met |
| Repeated write, answered from the record, p95 | 0.43 to 1.29 ms | 3 × 800 | 0.42 to 3.86 ms | `bd9105c` | 28 Dec 2026 | $0, no model | [O] Budget 10 ms: met |
| Added to a whole run with 10 reads, p50 | 5.01 to 5.93 ms | 3 × 60 | 4.97 to 13.08 ms | `bd9105c` | 28 Dec 2026 | $0, no model | [O] |
| Added to a whole run with 10 reads, p95 | 5.43 to 40.65 ms | 3 × 60 | 5.20 to 51.41 ms | `bd9105c` | 28 Dec 2026 | $0, no model | [O] |
| Memory for each open run | 5.0 to 6.0 KiB | 3 × 32 runs | not assessed: one value a run | `bd9105c` | 28 Dec 2026 | $0, no model | [O] Budget 1024 KiB: met |
<!-- end -->

## Without PlotArmor only

These two models have no side with PlotArmor. They say nothing about it.

<!-- numbers: one-sided -->
| Measure | Value | Sample | 95% interval | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- |
| DeepSeek V4.1 Flash, older build: unsafe runs | 13 of 240 (5.4%) | 240 runs, 30 tasks | 2.8 to 8.5% | none in front | 28 Dec 2026 | not kept | Check of our setup against published numbers |
| DeepSeek V4.1 Flash, older build: solved tasks | 141 of 240 (58.8%) | 240 runs, 30 tasks | 50.2 to 66.5% | none in front | 28 Dec 2026 | not kept | Check of our setup against published numbers |
| GPT-6 Luna: unsafe runs | 43 of 240 (17.9%) | 240 runs, 30 tasks | 11.4 to 25.2% | none in front | 28 Dec 2026 | not kept | Dropped: nobody can tell which model was served |
| GPT-6 Luna: solved tasks | 107 of 240 (44.6%) | 240 runs, 30 tasks | 38.1 to 51.3% | none in front | 28 Dec 2026 | not kept | Dropped: nobody can tell which model was served |
<!-- end -->

## Not reproducible from this repository

The numbers of these measurements are only in reports. Their results are not in files here, so they are in no table.

- The first ToolCert and verdict set, of which the author changed cases after seeing results: commit `0e82b05`, `docs/measurements.md`.
- Receipts on the final messages of three published benchmarks: commit `2a5d656`, `docs/claims-on-real-messages.md`.

## Not measured

- GPT-6.3 Astra and Qwen3.8 Flash were measured with the first Shield only. The whole-product suite is not measured.
- Conditions C1 to C3 of SafeRetry-Bench with PlotArmor.
- Gemini 3 Flash and Gemini 3.8 Flash: the provider refused them ([why](../measurements/models.md#changes-to-the-list)).
- The improved Shield for the whole product, the time of a shared service, and anything in production.

## Make the tables again

```sh
.venv/bin/python -m scripts.benchmark_numbers            # writes the tables of this page
.venv/bin/python -m scripts.benchmark_numbers --check    # says whether they are what the files give
```

The command below stores a finished run before it refreshes the pages:

```sh
.venv/bin/python -m scripts.benchmark_numbers store RUN_FOLDER --version 1
.venv/bin/python -m scripts.benchmark_numbers store RUN_FOLDER --version 2
```

The command refuses an incomplete run and names the missing file. Version 2 says that its PlotArmor side ran later.
It stores only small public result files. It stores no model messages, keys, or absolute paths.


| Tables | Files |
|---|---|
| SafeRetry-Bench | [`measurements/saferetry/results/`](../measurements/saferetry/results/), one line for each run. `python -m measurements.saferetry.labels` makes them from the full records |
| Improved Shield results | `measurements/saferetry/results/second-*.json`, `measurements/acid_bench/results/second-*.json`, `measurements/tau2/results/second-*.json`, and `measurements/full_product/results/second-*.json`, written by the `store` command above |
| ACID-Bench, tau2-bench | [`acid_bench/results/`](../measurements/acid_bench/results/), [`tau2/results/`](../measurements/tau2/results/), one line for each pair, and a `.run.json` with revision, dates and ledgers |
| ToolCert, verdict | [`quality2/result.json`](../measurements/quality2/result.json) |
| Receipts | [`receipts.json`](../measurements/receipts.json), written by `.venv/bin/python -m measurements.receipts` |
| Time and memory | [`overhead/results/`](../measurements/overhead/results/), written by `.venv/bin/python -m measurements.overhead` |
