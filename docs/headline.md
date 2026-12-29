# What the stored benchmark runs show

**The improved Shield is not measured yet.**

- DeepSeek V4.1 Flash 1214: unsafe runs not measured yet; solved tasks not measured yet.
- Qwen3.8 Flash: unsafe runs not measured yet; solved tasks not measured yet.
- GPT-6.3 Astra: unsafe runs not measured yet; solved tasks not measured yet.

Claude Haiku 5.5 was measured with the first Shield only.

These rows compare new runs with and without the same Shield. They do not compare the first Shield with the improved Shield: those runs happened on different days.

## SafeRetry-Bench

The first Shield is the stored baseline. The improved Shield has its own row when a complete run is stored.

| Model | First unsafe runs | First unsafe difference | First solved tasks | First solved difference |
| --- | --- | --- | --- | --- |
| DeepSeek V4.1 Flash 1214 | 24 of 240 (10.0%) → 7 of 240 (2.9%) | −7.1 points [−12.2, −2.5] | 143 of 240 (59.6%) → 135 of 240 (56.2%) | −3.3 points [−10.5, +3.8] |
| Claude Haiku 5.5 | 36 of 240 (15.0%) → 12 of 240 (5.0%) | −10.0 points [−17.1, −4.3] | 120 of 240 (50.0%) → 108 of 240 (45.0%) | −5.0 points [−10.2, 0.0] |
| Qwen3.8 Flash | 52 of 240 (21.7%) → 18 of 240 (7.5%) | −14.2 points [−21.0, −7.8] | 154 of 240 (64.2%) → 142 of 240 (59.2%) | −5.0 points [−11.0, +1.2] |
| GPT-6.3 Astra | 39 of 240 (16.2%) → 18 of 240 (7.5%) | −8.8 points [−15.7, −3.2] | 131 of 240 (54.6%) → 124 of 240 (51.7%) | −2.9 points [−7.8, +2.9] |

## What the columns mean

- PlotArmor commit and Shield tree identify the code that ran.
- Date (UTC), Spend classification, Limits, and Evidence status stay beside every result.
- A missing billing record makes spend `not assessed`; it never changes the comparison.
- bill absent; cost inconclusive.
- Unassessed claims are inconclusive.

## What this does not show

These are development results on synthetic tasks. They do not show production behavior or a result for the whole product.

[The full generated tables](benchmark-numbers.md) contain every stored result.
