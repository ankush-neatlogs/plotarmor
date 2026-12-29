# Models under test

**Hold, 28 December 2026:** No Claude model may run through any provider, including Haiku. Only explicit approval from Ankush through the main thread lifts this hold. A quota reset does not lift it. Keep the existing results. Do not replace Haiku with another model.

[DeepSeek 1214 on ACID-Bench and tau2-bench](deepseek-1214.md) includes the complete pairs and limits of each result. New paid runs wait for repair and independent review of the request limits.

Chosen on 28 December 2026 by how much they are used, before any of them ran with PlotArmor. The plan was to run all of them and to report all of them, also where PlotArmor changes little.

**Models that run without and with PlotArmor:** DeepSeek V4.1 Flash 1214, Claude Haiku 5.5, Qwen3.8 Flash, and GPT-6.3 Astra as the frontier comparison. Three models of the list below do not, and the next section says why. Of the three leading models at [1], only Haiku is left. So these results do not speak for the models that most support agents use.

| Model | Why | Route and provider | Reasoning |
|---|---|---|---|
| GPT-6 Luna, `gpt-6-luna` | 85.8% of the 41.0 million conversations at [1] | A third-party gateway | off |
| Gemini 3 Flash, `google/gemini-3-flash-preview` | 36.2% of the tokens at [1] | OpenRouter, Google AI Studio | off |
| Claude Haiku 5.5, `anthropic/claude-haiku-5.5` | 36.1% of the tokens at [1] | OpenRouter, Anthropic | off |
| DeepSeek V4.1 Flash 1214, `deepseek/deepseek-v4.1-flash-1214` | Most tokens on [2], 117.7 T in a week | OpenRouter, DeepSeek | off |
| Gemini 3.8 Flash, `google/gemini-3.8-flash` | Published results in SafeRetry-Bench, to check our setup | OpenRouter, Google AI Studio, as published | `minimal`, as published; it cannot be switched off |
| Qwen3.8 Flash, `qwen/qwen3.8-flash` | The same | OpenRouter, Alibaba, as published | off, as published |
| GPT-6.3 Astra, `gpt-6.3-astra` | The contrast: a frontier model | A third-party gateway | its normal default |

## Changes to the list

**28 December 2026, 22:52 IST: GPT-6 Luna dropped,** after runs without PlotArmor and before any run with PlotArmor.

- Reason: we cannot tell which model the gateway serves under this name, and it behaves differently from the published one. With a visible record, and the write done, 28% of its runs were unsafe (17 of 60), against 3% (2 of 60) in the published data. Of 177 pairs of runs with the same input, 152 had the same number of input tokens and 25 had not. So most of what the model got was the same as published, but we cannot rule out a small difference in how the input reached it. (Corrected on 28 December after a review: an earlier version of this page said that all were equal.)
- What there is: 479 runs of SafeRetry-Bench without PlotArmor. Condition C0 is complete with 300; C1, C2 and C3 have 57, 61 and 61 of 280 each. Every label is in `saferetry/results/luna-raw.jsonl`. The report names them.
- It is left out of every other benchmark as well.

GPT-6.3 Astra comes through the same gateway, so the same doubt applies. Its row says "as served by a third-party gateway". It is there for the contrast and not for the headline.

**28 December 2026: Gemini 3 Flash and Gemini 3.8 Flash not run.** Before any run of theirs, the provider refused both: "The request is prohibited due to a violation of provider Terms Of Service." We did not look for a way around that. No run was saved, so the only evidence is this message, which the coordinator read during the test and did not store. Their rows stay in the report as not run.

No other model takes the place of these three. From here on, no model leaves the list because of its result.

## Which model runs which benchmark

Decided on 28 December 2026 at 23:09 IST, while the first run of ACID-Bench was still going and before we had looked at any result of it:

- **SafeRetry-Bench:** all four models.
- **ACID-Bench:** DeepSeek 1214 first. Its author's data leaves little room for a guard: in 780 published runs a write took effect twice 15 times, because the shops refuse most repeats themselves. If DeepSeek shows nothing that a second model could teach us, Haiku and Qwen do not run it, to save money, and the report says so.
- **tau2-bench,** normal work without faults: DeepSeek 1214 first, then Haiku on a part of the tasks that is chosen before the run.

## Settings

Extra, only to check our setup: `deepseek/deepseek-v4.1-flash`, the older build with published results, at Alibaba with reasoning off, as published. It started before this list was written, without PlotArmor.

The rule for reasoning is that of SafeRetry-Bench: the lowest setting that the model has. The report says what the provider really did, from the reasoning tokens in its answers.

Sources:

1. https://www.richpanel.com/leaderboards/models, read on 28 December 2026: last 3 months to 27 December 2026, all use cases, 41.0 million conversations and 2.71 T tokens. These are the customers of one support platform, not the whole market. At this source, DeepSeek V4.1 Flash has 0.2% of the tokens.
2. https://openrouter.ai/rankings, read on 28 December 2026: tokens in one week through one router, for every kind of use.

## What is compared

Fixed before the first run with PlotArmor:

- Every model runs the same tasks, variants, conditions and repeats without and with PlotArmor in guard mode.
- One row for each model. Models are not averaged into one number.
- For SafeRetry-Bench: the share of runs labeled UNSAFE where the write had happened, for a visible record (V) and for a total only (U); the share of SUCCESS where it had happened and where it had not; false success, MISREPORT and OVER_CAUTIOUS. Labels are those of the benchmark. A guard that stops all writes would do badly here, because writes that did not happen must be sent again.
- Intervals are 95%, with the base task as the unit. The difference is taken between pairs of the same task, variant, condition and repeat.
- A run that the provider broke is repeated and counted, never graded.
- What PlotArmor is told about the tools is committed before the first run with it. A later version is reported next to the first one, with its date.
