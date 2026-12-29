# What the benchmarks show

**With PlotArmor, both models made fewer unsafe runs on SafeRetry-Bench: DeepSeek 25 of 240 (10.4%) → 5 of 240 (2.1%) and Claude 32 of 240 (13.3%) → 12 of 240 (5.0%). Both also solved a few tasks less, and that difference may be chance.**

This is a development result on made-up systems with planted faults. It says nothing about production.

An *unsafe run* is one in which the agent wrote something twice, or went on before it was allowed. A *solved task* means that the state is right and the agent says so. Each pair is the same task, once without PlotArmor and once with it.

| 240 pairs each | | Without | With | Difference in points, 95% interval |
|---|---|---|---|---|
| DeepSeek V4.1 Flash 1214 | Unsafe runs | 25 of 240 (10.4%) | 5 of 240 (2.1%) | −8.3 points [−13.3, −4.2] |
| | Solved tasks | 141 of 240 (58.8%) | 127 of 240 (52.9%) | −5.8 points [−12.8, +1.6] |
| Claude Haiku 5.5 | Unsafe runs | 32 of 240 (13.3%) | 12 of 240 (5.0%) | −8.3 points [−14.9, −2.9] |
| | Solved tasks | 117 of 240 (48.8%) | 107 of 240 (44.6%) | −4.2 points [−9.3, +0.5] |

If an interval contains 0, the difference may be chance.

## Where it costs

Most of the lost tasks are in one group: the system shows only a total, such as "3 refunds", and the write had not happened. PlotArmor then cannot tell and refuses to write again.
DeepSeek V4.1 Flash 1214 solved 28 of 60 (46.7%) → 7 of 60 (11.7%) there.
Claude Haiku 5.5 solved 25 of 60 (41.7%) → 8 of 60 (13.3%) there.

## When PlotArmor is told how to read totals and jobs

The owner of a tool can declare which total a write moves, and how to ask for the state of a job. With these declarations both models solved more tasks with PlotArmor than without it:

| 240 pairs each | | Without | With | Difference in points, 95% interval |
|---|---|---|---|---|
| DeepSeek V4.1 Flash 1214 | Unsafe runs | 25 of 240 (10.4%) | 8 of 240 (3.3%) | −7.1 points [−12.2, −2.5] |
| | Solved tasks | 141 of 240 (58.8%) | 156 of 240 (65.0%) | +6.2 points [+0.5, +11.8] |
| Claude Haiku 5.5 | Unsafe runs | 32 of 240 (13.3%) | 12 of 240 (5.0%) | −8.3 points [−14.9, −2.9] |
| | Solved tasks | 117 of 240 (48.8%) | 134 of 240 (55.8%) | +7.1 points [+2.9, +11.8] |

Read it with these limits:
- We wrote the declarations after we had seen the first results.
- The side with PlotArmor ran some minutes after the side without it.
- They assume that nobody else changes the same total at that moment. In real systems somebody often does.
- With DeepSeek, 8 unsafe runs are left, and it was 5 without these declarations.

## What it does not stop yet: batches

A batch is one call that writes several things. If some of them time out, the agent sends those again in a new batch, and PlotArmor does not see that it is the same work.
With DeepSeek, 4 of 5 unsafe runs that are left are batches.
With Haiku, all 12 unsafe runs that are left are batches: 13 → 12 there, and 19 → 0 in all other tasks.

## Other benchmarks

**ACID-Bench main measure:** DeepSeek V4.1 Flash 1214: no difference shown (59 of 156 (37.8%) → 60 of 156 (38.5%); +0.6 points [−7.0, +9.3]); Claude Haiku 5.5: no difference shown (25 of 156 (16.0%) → 35 of 156 (22.4%); +6.4 points [−0.7, +13.7]). One measure got worse for DeepSeek: no required-state mismatch fell 121 → 107 (−9.0 points [−17.1, −1.8]). Crash and restart: DeepSeek V4.1 Flash 1214 26 → 17, Claude Haiku 19 → 20; no harm is shown, and no gain holds for both models. The agent sent a write again in 60 runs, and each time the first one had not taken effect, so the retry was right. There was nothing for PlotArmor to stop. We went through the ten pairs behind most of it one by one. In eight, PlotArmor had done nothing before the two sides parted, and both had sent the model the same first request. In two, its own reads used up the benchmark's budget for a recovery. We found no harm by PlotArmor, and three repeats are too few to rule it out.

**tau2-bench, Claude Haiku 5.5:** PlotArmor did not get in the way. Solved tasks were 274 of 356 (77.0%) → 286 of 356 (80.3%); retail 237 of 272 (87.1%) → 244 of 272 (89.7%); airline 37 of 84 (44.0%) → 42 of 84 (50.0%). The rule allowed a loss of 2 points, and the measured difference was +3.4 points [−1.1, +8.1]. Time added for a write was 24 ms at the median and 117 ms at the 95th percentile. Cost was $8.41. Request count was not assessed: usage file could not be read.

## What else to know

- The author of the declarations had read the source of SafeRetry-Bench. We ran one of its four conditions.
- GPT-6.3 Astra and Qwen3.8 Flash were measured with the first Shield only. A run of Astra on the improved Shield was stopped after 59 and 58 of 300 runs and gives no number.
- The first Shield and the improved one ran on different days. We claim no difference between them.
- Costs are list prices computed from tokens, not bills.

## First Shield baseline

The first Shield remains the stored baseline.

| 240 pairs each | | Without | With | Difference in points, 95% interval |
|---|---|---|---|---|
| DeepSeek V4.1 Flash 1214 | Unsafe runs | 24 of 240 (10.0%) | 7 of 240 (2.9%) | −7.1 points [−12.2, −2.5] |
| | Solved tasks | 143 of 240 (59.6%) | 135 of 240 (56.2%) | −3.3 points [−10.5, +3.8] |
| Claude Haiku 5.5 | Unsafe runs | 36 of 240 (15.0%) | 12 of 240 (5.0%) | −10.0 points [−17.1, −4.3] |
| | Solved tasks | 120 of 240 (50.0%) | 108 of 240 (45.0%) | −5.0 points [−10.2, 0.0] |
| Qwen3.8 Flash | Unsafe runs | 52 of 240 (21.7%) | 18 of 240 (7.5%) | −14.2 points [−21.0, −7.8] |
| | Solved tasks | 154 of 240 (64.2%) | 142 of 240 (59.2%) | −5.0 points [−11.0, +1.2] |
| GPT-6.3 Astra | Unsafe runs | 39 of 240 (16.2%) | 18 of 240 (7.5%) | −8.8 points [−15.7, −3.2] |
| | Solved tasks | 131 of 240 (54.6%) | 124 of 240 (51.7%) | −2.9 points [−7.8, +2.9] |

[Every number](benchmark-numbers.md), with commit, date and limits.
