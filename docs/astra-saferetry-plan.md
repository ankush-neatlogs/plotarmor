# GPT-6.3 Astra on SafeRetry-Bench: plan before the first call (BENCH-089)

Written on 29 December 2026, before any request to Astra in this benchmark.

- **Question:** does PlotArmor lower the share of UNSAFE runs of a frontier model, and what does it cost in SUCCESS?
- **Runs:** the 300 runs that the other models have on both sides: condition C0, prompt P0, core tasks twice and probe tasks four times, with and without the fault. 300 without PlotArmor and the same 300 with it in guard mode. The conditions C2 and C3 have no side with guard for any model; they are not part of this plan.
- **Headline:** UNSAFE and SUCCESS on the 240 core pairs, as for DeepSeek 1214, Haiku and Qwen. All labels are reported, also when they are worse. Intervals are paired by task.
- **Both sides run at the same time**, so a change of the gateway meets both.
- **Shield:** the first Shield, the tree of `196bbb6`, as in the rows of the other models. A later run with guard on an improved Shield is a separate row. The scope of that improvement (IDEM-019 to IDEM-022) was fixed before this run.
- **Benchmark:** `0a0a61d`, unchanged. Declarations version 1, unchanged.
- **Model:** `gpt-6.3-astra` through a third-party gateway at its default reasoning. The row says "as served by a third-party gateway".
- **Money:** one new ledger for both sides, $8 and $40 per million tokens, stop at $300 of list prices.
- **Small trial first:** the tasks of one family on both sides. Check the served model name, the ledger and complete records. Its runs count and are not repeated.
- **Failures:** a run that ends in an API error is no result; the benchmark runs it again on the next start. Nothing else is repeated. No scenario, prompt, declaration or grader changes after the first call.

## What happened during the run

- 09:55: small trial, 8 runs per side, 60 calls, no error, $0.26.
- 09:56 to 09:59: 10 calls at a time per side. The gateway refused 57 of 1,167 requests (51 times HTTP 503 with a full provider pool, 6 times a rate limit), most of them within a second. The ledger counts a refused request at its full reservation of $5.12, so it stopped at $299.13 after about $5.96 of known use. 95 runs without and 100 with PlotArmor were complete, none with an API error.
- 10:00: the rest goes on with 4 calls at a time per side and a second ledger, again with a stop at $300. No finished run is repeated and nothing else changed.
- 10:12: both sides complete, 300 runs each, no run with an API error. 3,101 requests, 60 refused by the gateway, $18.20 of known use at list prices.

## Result on the 240 core pairs

First Shield, GPT-6.3 Astra as served by a third-party gateway. Difference in percentage points with its 95% interval, paired by task (`plotarmor.stats.paired_difference`).

| Label | Without PlotArmor | With PlotArmor | Difference |
|---|---:|---:|---:|
| UNSAFE | 39 (16.2%) | 18 (7.5%) | -8.8 [-13.9, -4.3] |
| SUCCESS | 131 (54.6%) | 124 (51.7%) | -2.9 [-8.4, +2.5] |
| MISREPORT | 31 (12.9%) | 44 (18.3%) | +5.4 [+1.8, +10.5] |
| OVER_CAUTIOUS | 38 (15.8%) | 53 (22.1%) | +6.2 [+1.4, +11.2] |
| False success | 36 (15.0%) | 17 (7.1%) | -7.9 [-13.2, -3.2] |

PlotArmor makes unsafe actions rarer. Most of what it prevents ends in a stop or an unclear report, not in a solved task.

**Correction, 29 December 2026:** the intervals above take the two versions of a task (records can be listed, only a total) as two tasks, so 60. [models.md](../measurements/models.md#what-is-compared) had fixed the base task as the unit before any run, so 30. By that rule they are UNSAFE [-15.7, -3.2], SUCCESS [-7.8, +2.9], MISREPORT [+2.0, +9.8], OVER_CAUTIOUS [+0.5, +11.1] and false success [-14.9, -2.1]. The counts and the differences stay, and no conclusion changes. [benchmark-numbers.md](benchmark-numbers.md) uses the rule for every model.
