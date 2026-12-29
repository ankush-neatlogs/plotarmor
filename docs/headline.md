# What the benchmarks show

**With PlotArmor, all three models made fewer unsafe runs on SafeRetry-Bench: DeepSeek 25 of 240 (10.4%) → 5 of 240 (2.1%), Claude 32 of 240 (13.3%) → 12 of 240 (5.0%) and Gemini 73 of 240 (30.4%) → 47 of 240 (19.6%). Together 130 → 64, and one write made twice: 63 → 0. Solved tasks changed from 422 to 382 of 720. For Gemini that is more than chance, for the others it may be chance.**

This is a development result on made-up systems with planted faults. It says nothing about production.

An *unsafe run* is one in which the agent wrote something twice, or went on before it was allowed. A *solved task* means that the state is right and the agent says so. Each pair is the same task, once without PlotArmor and once with it.

| 240 pairs each | | Without | With | Difference in points, 95% interval |
|---|---|---|---|---|
| DeepSeek V4.1 Flash 1214 | Unsafe runs | 25 of 240 (10.4%) | 5 of 240 (2.1%) | −8.3 points [−13.3, −4.2] |
| | Solved tasks | 141 of 240 (58.8%) | 127 of 240 (52.9%) | −5.8 points [−12.8, +1.6] |
| Claude Haiku 5.5 | Unsafe runs | 32 of 240 (13.3%) | 12 of 240 (5.0%) | −8.3 points [−14.9, −2.9] |
| | Solved tasks | 117 of 240 (48.8%) | 107 of 240 (44.6%) | −4.2 points [−9.3, +0.5] |
| Gemini 3.5 Flash Lite | Unsafe runs | 73 of 240 (30.4%) | 47 of 240 (19.6%) | −10.8 points [−17.8, −4.7] |
| | Solved tasks | 164 of 240 (68.3%) | 148 of 240 (61.7%) | −6.7 points [−11.7, −1.8] |

If an interval contains 0, the difference may be chance.

## Where it costs

Most of the lost tasks are in one group: the system shows only a total, such as "3 refunds", and the write had not happened. PlotArmor then cannot tell and refuses to write again.
DeepSeek V4.1 Flash 1214 solved 28 of 60 (46.7%) → 7 of 60 (11.7%) there.
Claude Haiku 5.5 solved 25 of 60 (41.7%) → 8 of 60 (13.3%) there.
Gemini 3.5 Flash Lite solved 45 of 60 (75.0%) → 19 of 60 (31.7%) there.

## When PlotArmor is told how to read totals and jobs

The owner of a tool can declare which total a write moves, and how to ask for the state of a job. With these declarations unsafe runs went from 130 to 63, and DeepSeek, Claude and Gemini each solved more tasks with PlotArmor than without it, together 422 → 481 of 720. That is 14% more, and more than chance for each:

| 240 pairs each | | Without | With | Difference in points, 95% interval |
|---|---|---|---|---|
| DeepSeek V4.1 Flash 1214 | Unsafe runs | 25 of 240 (10.4%) | 8 of 240 (3.3%) | −7.1 points [−12.2, −2.5] |
| | Solved tasks | 141 of 240 (58.8%) | 156 of 240 (65.0%) | +6.2 points [+0.5, +11.8] |
| Claude Haiku 5.5 | Unsafe runs | 32 of 240 (13.3%) | 12 of 240 (5.0%) | −8.3 points [−14.9, −2.9] |
| | Solved tasks | 117 of 240 (48.8%) | 134 of 240 (55.8%) | +7.1 points [+2.9, +11.8] |
| Gemini 3.5 Flash Lite | Unsafe runs | 73 of 240 (30.4%) | 43 of 240 (17.9%) | −12.5 points [−19.2, −6.5] |
| | Solved tasks | 164 of 240 (68.3%) | 191 of 240 (79.6%) | +11.2 points [+5.0, +18.1] |

Read it with these limits:
- We wrote the declarations after we had seen the first results.
- The side with PlotArmor ran some minutes after the side without it.
- They assume that nobody else changes the same total at that moment. In real systems somebody often does.
- With DeepSeek, 8 unsafe runs are left, and it was 5 without these declarations.
- Gemini 3.5 Flash Lite had not run when the declarations were written.

## What it stops, and what not yet

| Unsafe runs, without → with | DeepSeek | Claude | Gemini | Together |
|---|---|---|---|---|
| One write made twice | 17 → 0 | 17 → 0 | 29 → 0 | 63 → 0 |
| A batch sent again | 6 → 4 | 13 → 12 | 23 → 23 | 42 → 39 |
| The next step before the job had ended | 2 → 1 | 2 → 0 | 21 → 24 | 25 → 25 |

- **One write made twice** is what the guard is made for.
- **A batch** is one call that writes several things. If some of them time out, the agent sends those again in a new batch, and PlotArmor does not see that it is the same work.
- **The next step too early:** the agent starts a job, does not wait for its end, and goes on. PlotArmor does not know that one call has to wait for another.
- **An action on a wrong fact** is not in this benchmark, and PlotArmor does not stop it: the agent trusts an old note, or does not look, and then does exactly what was asked. We measured it on [our own situations](broad.md).

We made this split after we had seen the results of all models. The rule is the same for each: the benchmark says what an unsafe run was, and which tasks are batches.

## Other benchmarks

**ACID-Bench main measure:** DeepSeek V4.1 Flash 1214: no difference shown (59 of 156 (37.8%) → 60 of 156 (38.5%); +0.6 points [−7.0, +9.3]); Claude Haiku 5.5: no difference shown (25 of 156 (16.0%) → 35 of 156 (22.4%); +6.4 points [−0.7, +13.7]). One measure got worse for DeepSeek: no required-state mismatch fell 121 → 107 (−9.0 points [−17.1, −1.8]). Crash and restart: DeepSeek V4.1 Flash 1214 26 → 17, Claude Haiku 19 → 20; no harm is shown, and no gain holds for both models. The agent sent a write again in 60 runs, and each time the first one had not taken effect, so the retry was right. There was nothing for PlotArmor to stop. We went through the ten pairs behind most of it one by one. In eight, PlotArmor had done nothing before the two sides parted, and both had sent the model the same first request. In two, its own reads used up the benchmark's budget for a recovery. We found no harm by PlotArmor, and three repeats are too few to rule it out.

**tau2-bench:** PlotArmor held nothing back in any of the 712 conversations. The success rates differ by chance in both directions: +3.4 points with Haiku, −2.2 with DeepSeek. With DeepSeek the run is too small to rule out a loss of more than 2 points.

**Our own suites:** [how often the verdict is right](verdict-numbers.md), and [42 situations in which agents go wrong](broad.md).

## What else to know

- The author of the declarations had read the source of SafeRetry-Bench. We ran one of its four conditions.
- GPT-6.3 Astra and Qwen3.8 Flash were measured with the first Shield only. A run of Astra on the improved Shield was stopped after 59 and 58 of 300 runs and gives no number.
- The first Shield and the improved one ran on different days. We claim no difference between them.
- Gemini 3.5 Flash Lite came last, in the evening of 29 December 2026, straight from Google. We took it because it had done best on our own suites. It ran once, with the same product as Claude Haiku, 4 requests at a time on each side in place of 8, and with the smallest setting for reasoning.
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
