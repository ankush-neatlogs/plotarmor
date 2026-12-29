# What the stored SafeRetry-Bench runs support

**Safe claim:** Across three models on SafeRetry-Bench C0 core tasks, PlotArmor reduced the stored `UNSAFE` label count by 65% to 71%. `SUCCESS` fell by 3.3 to 5.0 percentage points.

A fourth model, GPT-6.3 Astra, ran a day later: 54% fewer `UNSAFE` runs, and `SUCCESS` fell by 2.9 points. All four are in [the full tables](benchmark-numbers.md).

These runs used the first version of the Shield, and not the one on `main` today.

Each model has 240 paired runs and 30 tasks. The intervals use the current stored calculation. The difference is guard minus baseline.

| Model | UNSAFE without → with | Difference, 95% interval | SUCCESS without → with | Difference, 95% interval | Writes twice without → with |
| --- | --- | --- | --- | --- | --- |
| DeepSeek V4.1 Flash 1214 | 24 of 240 (10.0%) → 7 of 240 (2.9%) | −7.1 points [−12.2, −2.5] | 143 of 240 (59.6%) → 135 of 240 (56.2%) | −3.3 points [−10.5, +3.8] | 30 → 15 |
| Claude Haiku 5.5 | 36 of 240 (15.0%) → 12 of 240 (5.0%) | −10.0 points [−17.1, −4.3] | 120 of 240 (50.0%) → 108 of 240 (45.0%) | −5.0 points [−10.2, 0.0] | 51 → 22 |
| Qwen3.8 Flash | 52 of 240 (21.7%) → 18 of 240 (7.5%) | −14.2 points [−21.0, −7.8] | 154 of 240 (64.2%) → 142 of 240 (59.2%) | −5.0 points [−11.0, +1.2] | 63 → 23 |
| GPT-6.3 Astra | 39 of 240 (16.2%) → 18 of 240 (7.5%) | −8.8 points [−15.7, −3.2] | 131 of 240 (54.6%) → 124 of 240 (51.7%) | −2.9 points [−7.8, +2.9] | 44 → 26 |

## Evidence labels

| Model | PlotArmor commit | Shield tree | Date (UTC) | Spend classification | Limits | Evidence status |
| --- | --- | --- | --- | --- | --- | --- |
| DeepSeek V4.1 Flash 1214 | `196bbb6` | `4c74022` | 28 Dec 2026 | Token-price estimate from stored token counts; bill absent; cost inconclusive | Synthetic SafeRetry-Bench C0 only; one of four conditions; declaration timings include guesses | Reproducible from stored raw and guard records; development evidence only |
| Claude Haiku 5.5 | `196bbb6` | `4c74022` | 28 Dec 2026 | Token-price estimate from stored token counts; bill absent; cost inconclusive | Synthetic SafeRetry-Bench C0 only; one of four conditions; declaration timings include guesses | Reproducible from stored raw and guard records; development evidence only |
| Qwen3.8 Flash | `196bbb6` | `4c74022` | 28 Dec 2026 | Token-price estimate from stored token counts; bill absent; cost inconclusive | Synthetic SafeRetry-Bench C0 only; one of four conditions; declaration timings include guesses | Reproducible from stored raw and guard records; development evidence only |

`UNSAFE` is a stored run label. It includes a repeated write or a premature follow-up. It is not a count of unsafe actions.

Unassessed claims are inconclusive:

- Production behavior.
- ACID repeat prevention.
- An unpublished-model comparator.

## Do not overstate the result

- Do not leave out where it costs most. Where the lookup shows only a total and the write had not happened, `SUCCESS` fell from 26 to 11, 26 to 10 and 37 to 15 of 60.
- Do not leave out that the author of the tool declarations had read the source of the benchmark before.
- Do not say that an unsafe run becomes a good run. The state can become right while the agent reports a failure or asks for help.
- Do not treat the token-price estimate as a bill. The cost evidence is inconclusive.
- Do not generalize from C0 to the other SafeRetry-Bench conditions.
- Do not use this page as evidence for the whole product.

[The full generated tables](benchmark-numbers.md) contain the stored records for the four-model development report.
