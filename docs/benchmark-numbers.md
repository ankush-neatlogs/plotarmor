# What was measured

<!-- numbers: summary -->
NOT COMPARED: DeepSeek V4.1 Flash 1214: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity; Claude Haiku 5.5: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity; Qwen3.8 Flash: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity; GPT-6.3 Astra: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity
<!-- end -->

The ACID-Bench, tau2-bench and SafeRetry-Bench comparisons are not assessed. Their saved aggregate results lack the evidence needed for a certified comparison. Descriptive counts remain below where the files support them.

## Before and after

<!-- numbers: headline -->
| Benchmark, model | Measure | Without → with | Difference, 95% interval | Sample | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Unsafe runs | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Unsafe runs | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Unsafe runs | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, GPT-6.3 Astra | Unsafe runs | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Clean recovery after a fault | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [A] |
| tau2-bench, DeepSeek V4.1 Flash 1214 | Solved tasks, no faults | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [T] |
<!-- end -->

- **Unsafe run:** the benchmark found a write that happened twice, or a follow-up that came before its condition was met. **Solved task:** the state is right and the agent says so.
- **→** goes from the agent alone to the same agent with PlotArmor in guard mode, on the same tasks and repeats. The difference is in percentage points. If its interval contains 0, the result may be chance.
- The interval averages the repeats of a task first and then compares the tasks (`plotarmor.stats.paired_difference`). On SafeRetry-Bench, a task is the base task, as [fixed before the first run](../measurements/models.md#what-is-compared).

**How to read the other columns**

- **PlotArmor:** the commit that ran, and the git tree of its Shield. `4c74022` and `66b387d` are the same first Shield; the first only lets a simulation set the clock.
- **Spend:** list prices for both sides of that model together, not for one row, and not a bill. *From tokens* is the use in the stored runs. *By ledger* also has small trials and runs that were cut off. A failed request reports no use and is not in the sum.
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
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Writes made twice | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Said success, and it was not | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Right state, reported as failure or unclear | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Gave up although nothing was written | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Unfinished | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Writes made twice | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Said success, and it was not | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Right state, reported as failure or unclear | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Gave up although nothing was written | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Unfinished | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Writes made twice | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Said success, and it was not | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Right state, reported as failure or unclear | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Gave up although nothing was written | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Unfinished | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, GPT-6.3 Astra | Writes made twice | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Said success, and it was not | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Right state, reported as failure or unclear | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Gave up although nothing was written | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Unfinished | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Same write changed the state twice | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [A] None to prevent |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Clean recovery, PlotArmor's own reads not counted | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [A] Our second grade of the same runs |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Recovery took too many steps | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [A] PlotArmor's reads count as steps |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Wrong final state | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [A] |
| ACID-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [A] |
<!-- end -->

## Where it helps and where it hurts

The SafeRetry-Bench comparison is not assessed because its saved aggregate results lack complete evidence.

<!-- numbers: cells -->
| Benchmark, model | Measure | Without → with | Difference, 95% interval | Sample | PlotArmor | Date | Spend | Limits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks: records can be listed, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Unsafe runs: records can be listed, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks: records can be listed, write did not happen | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks: only a total, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Unsafe runs: only a total, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks: only a total, write did not happen | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, DeepSeek V4.1 Flash 1214 | Solved tasks: clear failure | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks: records can be listed, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Unsafe runs: records can be listed, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks: records can be listed, write did not happen | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks: only a total, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Unsafe runs: only a total, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks: only a total, write did not happen | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Claude Haiku 5.5 | Solved tasks: clear failure | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks: records can be listed, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Unsafe runs: records can be listed, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks: records can be listed, write did not happen | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks: only a total, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Unsafe runs: only a total, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks: only a total, write did not happen | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, Qwen3.8 Flash | Solved tasks: clear failure | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks: records can be listed, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Unsafe runs: records can be listed, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks: records can be listed, write did not happen | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks: only a total, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Unsafe runs: only a total, write happened | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks: only a total, write did not happen | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
| SafeRetry-Bench, GPT-6.3 Astra | Solved tasks: clear failure | NOT_COMPARED | not assessed: missing reservations, provider usage IDs, seeds, frozen scenario hashes, grade traces, resume bindings, matching PlotArmor/Shield trees, provider identity | not assessed | not assessed | not assessed | not assessed | [S] [P] |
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

- The whole product at once, against the agent alone (BENCH-034).
- GPT-6.3 Astra on ACID-Bench and tau2-bench ([planned](astra-acid-tau2-plan.md)), and Claude Haiku and Qwen on either.
- Conditions C1 to C3 of SafeRetry-Bench with PlotArmor.
- Gemini 3 Flash and Gemini 3.8 Flash: the provider refused them ([why](../measurements/models.md#changes-to-the-list)).
- An improved Shield, the time of a shared service, and anything in production.

## Make the tables again

```sh
.venv/bin/python -m scripts.benchmark_numbers            # writes the tables of this page
.venv/bin/python -m scripts.benchmark_numbers --check    # says whether they are what the files give
```

It reads the files below, measures nothing and calls no model. A test fails if this page and the files differ.

| Tables | Files |
|---|---|
| SafeRetry-Bench | [`measurements/saferetry/results/`](../measurements/saferetry/results/), one line for each run. `python -m measurements.saferetry.labels` makes them from the full records |
| ACID-Bench, tau2-bench | [`acid_bench/results/`](../measurements/acid_bench/results/), [`tau2/results/`](../measurements/tau2/results/), one line for each pair, and a `.run.json` with revision, dates and ledgers |
| ToolCert, verdict | [`quality2/result.json`](../measurements/quality2/result.json) |
| Receipts | [`receipts.json`](../measurements/receipts.json), written by `.venv/bin/python -m measurements.receipts` |
| Time and memory | [`overhead/results/`](../measurements/overhead/results/), written by `.venv/bin/python -m measurements.overhead` |
