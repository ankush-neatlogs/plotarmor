# What we may say about the published benchmark

The numbers of SafeRetry-Bench with version 1 of the guard were recomputed by an independent reviewer (GPT-6.3 Astra, 28 December 2026) from the stored runs. All counts, pairs and labels are right. The first wording was rejected.

**The sentence that stands:** "Across three models on SafeRetry-Bench C0 core tasks, PlotArmor reduced UNSAFE labels by 65 to 71%, while SUCCESS fell by 3.3 to 5.0 percentage points."

| 240 pairs each | UNSAFE | Difference in points, 95% | Writes that happened twice | SUCCESS |
|---|---|---|---|---|
| DeepSeek V4.1 Flash 1214 | 24 → 7 | −7.1 [−11.6, −2.5] | 30 → 15 | 143 → 135 |
| Claude Haiku 5.5 | 36 → 12 | −10.0 [−15.7, −4.3] | 51 → 22 | 120 → 108 |
| Qwen3.8 Flash | 52 → 18 | −14.2 [−20.5, −7.8] | 63 → 23 | 154 → 142 |

**Not to be said:**

- "Cuts unsafe actions to a third." UNSAFE is a label for a run. The writes that happened twice fell by a half to two thirds.
- That an unsafe run becomes a good one. Of 81 runs that are no longer UNSAFE, 18 became SUCCESS and 58 became MISREPORT: the state is right, but the agent reports a failure. In 21 of the 81, guard did nothing, so chance or the model did it. Six runs became UNSAFE that were not.
- Anything about production. These are fake systems with planted faults, and one condition of four.

**Always to be said with it:**

- Where the lookup shows only a total and the write had not happened, SUCCESS fell from 26 to 11, 26 to 10 and 37 to 15 of 60. In the extra tasks with a clear failure it fell from 51 to 40, 47 to 40 and 55 to 40 of 60.
- The author of the declarations had read the source of the benchmark before, also its hidden parts. Three times in them are guesses (30 seconds for a request, 10 minutes for a job, 5 seconds until a write shows).
- Our check against the published numbers: Qwen 52 against 54 UNSAFE of 240, the older DeepSeek build 13 against 24.
- Requests that the provider broke are repeated by the benchmark and leave no trace in its records.

**Later results:** GPT-6.3 Astra ran on 29 December 2026 and is not in the sentence above, which the reviewer signed for three models. [benchmark-numbers.md](benchmark-numbers.md) has all four, computed from the stored runs. Its intervals are slightly wider than those here, because they allow for skewed values.
