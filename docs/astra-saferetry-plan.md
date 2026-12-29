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
