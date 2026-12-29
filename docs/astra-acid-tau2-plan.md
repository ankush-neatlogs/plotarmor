# GPT-6.3 Astra on ACID-Bench and tau2-bench: plan before the first call (BENCH-090, BENCH-091)

Written on 29 December 2026, before any request to Astra in these two benchmarks. It follows the plans of the DeepSeek 1214 runs.

- **Code:** `e7b7841` on main. Its Shield and runtime are the ones of the DeepSeek runs, so the columns can be compared. A later run on an improved Shield is a separate row.
- **ACID-Bench** `c8ed9f7`, declarations 1: all 52 scenarios, three repeats, `--both` (each repeat without PlotArmor and then with it), 8 workers. Main measure: Strict Clean Pass, official grade. Also: identical writes that change the state twice, passes without the guard's own reads, runs over the step limit, tau task success.
- **tau2-bench** `9daa383`, declarations 2: the 68 retail and 21 airline tasks, four trials, seed 300, 4 at a time per side, both sides at the same time. The customer is DeepSeek 1214 for both. Main measure: task success and the difference with its paired interval. A loss above two points matters.
- **Model:** `gpt-6.3-astra` through a third-party gateway at its default reasoning, $8 and $40 per million tokens.
- **Money at list prices, new ledgers:** ACID $700. tau2 $1,300 for Astra and $20 for the customer. SafeRetry has $300 of its own; together $2,300 of the $2,500.
- **Small trial first**, kept apart from the results: ACID scenario A-01 once on both sides; tau2 1% of the retail tasks once on both sides.
- **Everything is reported**, also a loss. A failure of the gateway is not a result of the agent. No task, prompt, declaration or grader changes after the first call.
- **Reports:** the comparison commands accept only the recorded DeepSeek plan. They need the Astra plan added before they can certify these runs. That is a change of the check on the inputs, not of a grade.
