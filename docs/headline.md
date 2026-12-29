# What the stored benchmark runs show

**For the improved Shield, DeepSeek V4.1 Flash 1214 has unsafe runs fewer and solved tasks no clear difference; Claude Haiku 5.5 has unsafe runs fewer and solved tasks no clear difference.**

- DeepSeek V4.1 Flash 1214: unsafe runs fewer; solved tasks no clear difference.
- Claude Haiku 5.5: unsafe runs fewer; solved tasks no clear difference.

Qwen3.8 Flash and GPT-6.3 Astra were measured with the first Shield only.

These rows compare new runs with and without the same Shield. They do not compare the first Shield with the improved Shield: those runs happened on different days.

## Improved Shield, declarations version 1

| Model | Unsafe runs | Solved tasks |
| --- | --- | --- |
| DeepSeek V4.1 Flash 1214 | 25 of 240 (10.4%) → 5 of 240 (2.1%) | 141 of 240 (58.8%) → 127 of 240 (52.9%) |
| Claude Haiku 5.5 | 32 of 240 (13.3%) → 12 of 240 (5.0%) | 117 of 240 (48.8%) → 107 of 240 (44.6%) |

Version 2 shows what changes when the Shield is told about totals and jobs. DeepSeek V4.1 Flash 1214: unsafe runs 25 of 240 (10.4%) → 8 of 240 (3.3%); solved tasks 141 of 240 (58.8%) → 156 of 240 (65.0%); Declarations were written after first results; without PlotArmor ran 15:14 to 15:25 IST and the later side ran 15:32 to 15:43 IST; it leaves 8 unsafe runs where version 1 left 5; 7 of 8 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime. Claude Haiku 5.5: unsafe runs 32 of 240 (13.3%) → 12 of 240 (5.0%); solved tasks 117 of 240 (48.8%) → 134 of 240 (55.8%); Declarations were written after first results; without PlotArmor ran 15:31 to 15:40 IST and the later side ran 15:41 to 15:50 IST; it leaves 12 unsafe runs where version 1 left 12; 12 of 12 unsafe runs left are batches; it assumes no other writer changes the same total in the meantime.

ACID-Bench, DeepSeek V4.1 Flash 1214: Strict Clean Pass 59 of 156 (37.8%) → 60 of 156 (38.5%), no difference shown; no required-state mismatch 121 of 156 (77.6%) → 107 of 156 (68.6%); same write twice 0 of 156 (0.0%) → 0 of 156 (0.0%). The crash-and-restart class remains unexplained. Without PlotArmor the agent sent the same write again in 60 runs; with PlotArmor it did so in 51 runs. No write that had taken effect was sent again (0 and 0); counted from the traces on 29 December 2026.
The group that costs most is DeepSeek V4.1 Flash 1214: 28 of 60 (46.7%) → 7 of 60 (11.7%) solved tasks where only a total can be read and the write had not happened; Claude Haiku 5.5: 25 of 60 (41.7%) → 8 of 60 (13.3%) solved tasks where only a total can be read and the write had not happened.
A batch is one call that writes several items. If some items time out, the agent sends only those items again as a new batch. The Shield does not see that an item is the same action.
DeepSeek V4.1 Flash 1214: 4 of 5 unsafe runs left are in category C.
Claude Haiku 5.5: categories A and B have 19 to 0 unsafe runs; category C has 13 to 12.
Claude Haiku 5.5: 12 of 12 unsafe runs left are in category C.
This is a development result on synthetic systems. The author of the declarations had read the benchmark source. SafeRetry uses one condition of four. This page makes no production claim.

## First Shield baseline

The first Shield remains the stored baseline.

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
- Cost is a list-price estimate from recorded tokens, not a provider invoice.
- Unassessed claims are inconclusive.

## What this does not show

These are development results on synthetic tasks. They do not show production behavior or a result for the whole product.

[The full generated tables](benchmark-numbers.md) contain every stored result.
