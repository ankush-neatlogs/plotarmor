# Statistics

BENCH-055 to BENCH-058 and STAB-010. `plotarmor.stats` is the only place in the product and the benchmark that does statistics. It puts an interval on a number and refuses when the data cannot carry one.

- **Owner:** the Statistics lane. **Depends on:** the standard library only. It imports nothing else of PlotArmor.
- **Input:** one `Measurement` for each run. **Output:** a result with its interval, or `NotEnoughData`.
- **Check:** `.venv/bin/python -m unittest discover -s tests -p 'test_stats*'`, about 5 seconds.

## What goes in

```python
Measurement(scenario="refund-timeout", agent="scripted-retry", repeat=3, value=1.0)
```

`value` is one number from one run: 1.0 or 0.0 for an outcome, or a cost, a time, a count. Each measure has its own list of measurements and its own result, so one measure cannot hide another.

`repeat` tells the runs of one agent on one scenario apart. If a scenario has several seeds, put the seed in it: `"7:0"`. A comparison takes two lists, baseline and candidate, with the same scenarios, agents and repeats.

## What the benchmark calls

Rates and differences of rates are shares: 0.02 is 2 points. A ratio is 1.0 for no change.

| For | Values | Call | Gate |
|---|---|---|---|
| Task success | 1.0 if the run succeeded | `paired_difference(raw, full)` | `gate(result, 0.02, "higher_is_better")` |
| Recovery | The same, only scenarios with a fault | `paired_difference(raw, full)` | `gate(result, 0, "higher_is_better", must_improve=True)` |
| Stability | 1.0 if the run succeeded | `paired_disagreement_change(raw, full)` | `gate(result, 0.05, "lower_is_better")` |
| Cost | Cost of the run | `paired_ratio(raw, full)` | `gate(result, 0.05, "lower_is_better")` |
| Latency | Time of the run | `paired_ratio(raw, full)` | `gate(result, 0.10, "lower_is_better")` |
| Variance over repeats of a cost or a time | The cost or the time | `paired_variance_change(raw, full)` | `gate(result, margin, "lower_is_better")`, with the margin in the square of the unit |
| A count that must be zero | 1.0 if it happened in the run | `event_rate(runs)` | `result.events == 0`, and show `result.sentence` |
| How often harm happens, before and after | 1.0 if it happened in the run | `event_rate(raw)`, `event_rate(full)`, `paired_difference(raw, full)` | `gate(result, 0, "lower_is_better", must_improve=True)` |
| One agent alone | As above | `by_agent(paired_difference, raw, full)` | None. It is shown and decides nothing |
| p-values of several measures | | `holm_adjust({"success": p, "cost": p})` | |
| Repeats of one agent on one scenario | Successes and trials | `proportion(successes, trials)` | |

`gate` answers `met`, `not met` or `cannot tell`. "Shown to be worse" in [benchmark.md](benchmark.md) is `not met`. A refused comparison can be passed to `gate` as it is, and cannot tell. Only `met` is true, and a refusal is false.

`minimum_scenarios` is 6 unless the caller raises it. It cannot be lowered. The first suite of the benchmark passes 18.

What a reader of a gate must know:

- **Rare harm in scenarios that differ very strongly.** With harm in 5% of runs and 70% of the variance between scenarios, the interval held the truth only 89 to 90 times in 100 in the reviewer's own runs, not 95. A gate on such a measure is a little too sure.
- **The p-value needs signs that are independent and equally likely.** It asks whether each scenario's difference is as likely to be above zero as below, each scenario by itself. Scenarios that share a cause, such as one fault used in several of them, make it too small.
- **A ratio is the ratio of a typical scenario, not of the two bills.** A cheap scenario counts as much as a dear one. The ratio of the totals is `candidate / baseline` of the result, without an interval.
- **A measure without any spread cannot tell.** That is decided: 100% on both sides in every scenario is stated as what was seen, and its gate stays "cannot tell".

## The scenario is the unit

Runs of one scenario resemble each other, whichever agent made them. So the repeats of each agent are averaged, then the agents of the scenario, and there is one value for each scenario. Every interval and p-value is made from these values. Three agents on 18 scenarios are 18 pieces of evidence, not 54. More repeats make a scenario's value steadier. Only more scenarios are more evidence.

A comparison is refused if a run has no partner on the other side, or if not every scenario was run by the same agents. A pair is never dropped.

## The interval

The 95% interval is a Student t interval over the scenarios' values, lengthened on the side to which they are skewed.

The reason is that harm is usually rare and sits in a few scenarios. A plain t interval is then too short on the side of those scenarios: in the simulation below it holds the truth as few as 82 times in 100 instead of 95, and 88 with 18 scenarios. Hall's transformation (*Journal of the Royal Statistical Society B* 54(1), 1992) moves both ends of the interval toward the skewed side. Skewness measured on a few scenarios is itself uncertain. When the transformation was tried alone, it made other cases worse: for harm with no change it held 87 to 90 times in 100. So only the end that moves outward is used. The interval is never shorter than the plain t interval on either side, and the estimate is seldom in its middle.

For cost and time the interval is made on the logarithm of each scenario's ratio. The estimate is then the geometric mean of the scenarios' ratios: the typical ratio of a scenario, in which a cheap scenario counts as much as a dear one. It is not the ratio of the two bills. That ratio is `candidate / baseline` of the result, shown without an interval.

The percentile bootstrap of the first version is gone. In its review the intervals held the truth 50 times in 100 with 2 units and 92 with 18.

## The p-value

If the candidate changed nothing, a scenario's value is as likely to be above zero as below. The p-value is the share of all sign patterns of the scenarios whose mean is at least as far from zero as the observed one. Up to 30 scenarios with a value other than zero every pattern is counted. A scenario with a value of zero is the same under both signs and is left out. Above 30, 20000 patterns are drawn with the seed that the result names. Patterns whose sums differ by less than a billionth of the largest possible sum are a tie.

The p-value assumes less than the interval. So the interval is made to hold "no change" whenever the p-value is not below 5%. The reverse can happen: a p-value below 5% with an interval that still holds no change, when one scenario is far from the others. The gate goes by the interval.

**A difference can be shown only if at least 6 scenarios differ.** With harm in 4 scenarios without PlotArmor and in none with it, the p-value is 2 of 16 patterns, 0.125, however many repeats there are. With 6 it is 0.031.

## How often harm happens

`event_rate` is for one side. Its `sentence` can go into a report as it is.

Some harm, in a few scenarios:

> 12 of 90 trials, in 6 of 18 scenarios. The rate over the scenarios is 13.3%, and its 95% interval is 3.7% to 24.8%. Trials of one scenario resemble each other, so the interval is made from the scenarios, not from the trials.

No harm:

> 0 of 90 trials in 18 scenarios. This does not show that it never happens. With 95% confidence the true rate is below 3.3% if all trials are independent, and below 15.3% if trials of one scenario always end alike. The truth is between the two. More repeats move only the first number; more scenarios move both.

Below `minimum_scenarios`, or if not every scenario was run by the same agents, there is only the count, also for a count of zero.

A count of zero has no interval around zero. It has an upper bound: the largest rate at which seeing nothing still has a chance of 5%. How much the trials of one scenario resemble each other cannot be learned from a side on which nothing happened, so both ends are given. With 18 scenarios the cautious bound is 15.3%, with 30 it is 9.5%, and with 60 it is 4.9%. In the simulation below, a rate with the bound for independent trials held the truth as few as 73 times in 100, and with the cautious one at least 96.

For these two sides the difference is -13.3 points, with an interval from -24.8 to -3.7 points and a p-value of 0.031. With harm in 4 scenarios instead of 6 (9 of 90 trials) the difference is -10 points, the interval is from -26.7 to 0 points, and the gate cannot tell.

`proportion(successes, trials)` is for trials that are independent: the repeats of one agent on one scenario. It gives the Wilson interval (Brown, Cai and DasGupta, *Statistical Science* 16(2), 2001). For 0 of 90 its upper end is 4.1%, a little above the 3.3% of the sentence, because it is the end of a two-sided interval.

## Drift over repeats

`drift` takes the path, the cost and the time of every repeat of one agent on one scenario, from the same state and with the same seed (SCN-054). A path is the list of the agent's calls in their order, each with how it ended; `plotarmor.bench.graders.path` reads it from the ledger of a trial. The result says how many different paths there were, how many of the pairs of repeats took different paths, and the most frequent path. For cost and time it gives the least, the middle and the greatest value, and their distance as a share of the middle one. It refuses fewer than 5 repeats, and it says nothing about how much drift is too much: no gate uses it, and the report does not show it yet.

## Several measures

`holm_adjust` takes the p-values of every measure that was tested, by the name each has in the report. It returns the adjusted values, the method, "Holm step-down" (Holm, *Scandinavian Journal of Statistics* 6(2), 1979), and the family. A report prints all three. A refused measure has no p-value and is not in the family.

## When it refuses

`NotEnoughData` has a reason, a sentence for the reader, and no estimate. `number_needed` is how many more would lift the refusal, or nothing if more of the same would not help.

| Reason | When | What still can be shown |
|---|---|---|
| `no_runs` | Nothing was given | |
| `one_run` | One run for a rate, or one repeat for a spread or a variance | The count, in `observed` |
| `too_few_runs` | Fewer runs than the caller's minimum | The count |
| `too_few_scenarios` | Fewer than 6 scenarios, or than the caller's minimum | The count |
| `missing_pairs` | A run has no partner on the other side | The keys, in `missing` |
| `uneven_agents` | Not every scenario was run by the same agents | Each agent alone, with `by_agent` |
| `no_spread` | Every scenario gives the same value, up to rounding | The value, as what was seen: the ratio itself for a ratio |
| `not_positive` | A ratio to or from a scenario whose mean is zero | The difference |
| `unknown_values` | The cost or the time of a repeat is unknown, for drift | The other measures of drift |

`no_spread` is the one to expect. If success is 100% on both sides in every scenario, or a scripted agent costs the same with and without PlotArmor, there is nothing to make an interval from, and the gate cannot tell. The sentence gives the value.

These are errors, not refusals: a value that is not a finite number, two runs with the same scenario, agent and repeat, a value other than 1.0 or 0.0 where an outcome is expected, a negative cost, a minimum below the floor, and values so large that the result is not a number.

A result does not depend on the order of the runs or on the version of Python, because sums are exact (`math.fsum`). The tests pass on Python 3.11 to 3.15, and 544 results that were compared digit for digit were the same on all five.

## Planning

All three count values that are independent of each other. Runs of one scenario are not.

- `independent_values_for_mean_precision(standard_deviation, half_width)`: how many scenarios a comparison needs. With a spread of 20 points between scenarios, 5 points to each side need 64 scenarios.
- `independent_runs_for_rate_precision(half_width, expected_rate=...)`: how many repeats of one agent on one scenario a rate needs. The answer holds for that number and every larger one, and can be a few runs more than the least.
- `independent_runs_to_rule_out_rate(limit)`: how many runs without an event put the bound at or below the limit. 59 for 5%, 299 for 1%. If the runs of a scenario end alike, this is the number of scenarios.

## How far the intervals can be trusted

`python -m plotarmor.stats.simulation --table` invents benchmarks whose true answer is known, puts each through the functions above, and counts how often the interval holds the truth. The seed is fixed. The table is from one run of 1000 benchmarks for each number, which took under three minutes. A number near 95% is uncertain by about 1.5 points. The tests run a shorter study and fail below 93%.

The invented benchmarks:

- **Success:** 70% of runs succeed. "Better" turns a third of the failures into successes.
- **Harm:** 10% of runs do harm. "Mostly stopped" stops four of five.
- **Cost:** skewed, and some scenarios cost many times more than others. "3% more" is the typical ratio.
- **Scenarios differ: yes** means that 30% of the variance is between scenarios, and all agents meet the same scenario. **No** means that every run is alike.

What it shows:

- **With 18 scenarios every interval holds the truth at least 95 times in 100.** With 12 it is at least 93, and with 6 at least 92.
- **The weak spot is rare harm in few scenarios.** With 6 scenarios that differ and 30 runs in each, the rate of harm and its difference hold 92 to 94 times in 100. With 6 scenarios and 3 runs in each, one benchmark in four is refused, because no scenario showed harm.
- **No change is called a change at most 6 times in 100**, also with three agents on each scenario. In its review the first version did so 22 times in 100.
- **The intervals of differences are wider than they need to be when nothing changed.** They hold 96 to 100 times in 100, so a gate says "cannot tell" more often than it would have to.
- The coverage in brackets is what a rate would have if a count of zero were given the bound for independent trials. It falls to 73, where the cautious bound holds at least 96 times in 100.
- "Plain t interval" is what the difference would have without the lengthening. It is not used.

What it does not show:

- Other kinds of benchmark. If harm sits in one scenario of 18, or scenarios differ more than here, coverage can be lower.
- Whether the scenarios stand for real use. The interval says how the number would vary over other scenarios like these. The scenarios of the benchmark are chosen by hand.
- The change in variance of costs is checked only for no change.

| Case | Measure | Scenarios differ | Agents x repeats | Coverage at 6, 12, 18 scenarios | Plain t interval | False alarms | Refused |
|---|---|---|---|---|---|---|---|
| success, no change | difference of rates | yes | 1 x 3 | 100%, 98%, 98% | 96%, 96%, 95% | 0%, 2%, 2% | 1%, 0%, 0% |
| success, no change | change in disagreement | yes | 1 x 3 | 100%, 99%, 98% |  | 0%, 1%, 2% | 6%, 0%, 0% |
| success, no change | difference of rates | yes | 2 x 5 | 100%, 96%, 96% | 96%, 95%, 95% | 0%, 4%, 4% | 0%, 0%, 0% |
| success, no change | change in disagreement | yes | 2 x 5 | 100%, 97%, 96% |  | 0%, 3%, 4% | 0%, 0%, 0% |
| success, no change | difference of rates | yes | 3 x 10 | 99%, 96%, 96% | 96%, 95%, 95% | 1%, 4%, 5% | 0%, 0%, 0% |
| success, no change | change in disagreement | yes | 3 x 10 | 99%, 96%, 96% |  | 1%, 4%, 5% | 0%, 0%, 0% |
| success, no change | difference of rates | no | 1 x 3 | 100%, 98%, 97% | 95%, 95%, 95% | 0%, 2%, 3% | 0%, 0%, 0% |
| success, no change | change in disagreement | no | 1 x 3 | 100%, 98%, 98% |  | 0%, 2%, 2% | 2%, 0%, 0% |
| success, no change | difference of rates | no | 2 x 5 | 99%, 98%, 97% | 96%, 96%, 96% | 1%, 3%, 3% | 0%, 0%, 0% |
| success, no change | change in disagreement | no | 2 x 5 | 99%, 97%, 97% |  | 1%, 3%, 3% | 0%, 0%, 0% |
| success, no change | difference of rates | no | 3 x 10 | 99%, 97%, 96% | 95%, 95%, 95% | 1%, 4%, 4% | 0%, 0%, 0% |
| success, no change | change in disagreement | no | 3 x 10 | 98%, 96%, 96% |  | 2%, 5%, 5% | 0%, 0%, 0% |
| success, better | difference of rates | yes | 1 x 3 | 94%, 95%, 95% | 93%, 95%, 94% |  | 2%, 0%, 0% |
| success, better | change in disagreement | yes | 1 x 3 | 98%, 97%, 95% |  |  | 6%, 0%, 0% |
| success, better | difference of rates | yes | 2 x 5 | 95%, 95%, 96% | 94%, 94%, 94% |  | 0%, 0%, 0% |
| success, better | change in disagreement | yes | 2 x 5 | 97%, 96%, 96% |  |  | 0%, 0%, 0% |
| success, better | difference of rates | yes | 3 x 10 | 94%, 96%, 95% | 91%, 94%, 93% |  | 0%, 0%, 0% |
| success, better | change in disagreement | yes | 3 x 10 | 96%, 96%, 96% |  |  | 0%, 0%, 0% |
| success, better | difference of rates | no | 1 x 3 | 96%, 97%, 96% | 94%, 95%, 95% |  | 0%, 0%, 0% |
| success, better | change in disagreement | no | 1 x 3 | 99%, 95%, 96% |  |  | 1%, 0%, 0% |
| success, better | difference of rates | no | 2 x 5 | 96%, 96%, 95% | 95%, 95%, 94% |  | 0%, 0%, 0% |
| success, better | change in disagreement | no | 2 x 5 | 95%, 96%, 95% |  |  | 0%, 0%, 0% |
| success, better | difference of rates | no | 3 x 10 | 97%, 96%, 95% | 96%, 96%, 95% |  | 0%, 0%, 0% |
| success, better | change in disagreement | no | 3 x 10 | 96%, 96%, 95% |  |  | 0%, 0%, 0% |
| harm, no change | difference of rates | yes | 1 x 3 | 100%, 100%, 99% | 100%, 99%, 97% | 0%, 0%, 1% | 21%, 3%, 2% |
| harm, no change | rate, baseline | yes | 1 x 3 | 100%, 100%, 100% (100%, 91%, 98%) |  |  | 0%, 0%, 0% |
| harm, no change | rate, candidate | yes | 1 x 3 | 100%, 100%, 99% (100%, 94%, 98%) |  |  | 0%, 0%, 0% |
| harm, no change | difference of rates | yes | 2 x 5 | 100%, 99%, 98% | 100%, 98%, 97% | 0%, 1%, 2% | 7%, 1%, 0% |
| harm, no change | rate, baseline | yes | 2 x 5 | 100%, 97%, 98% (88%, 96%, 98%) |  |  | 0%, 0%, 0% |
| harm, no change | rate, candidate | yes | 2 x 5 | 100%, 98%, 98% (90%, 97%, 98%) |  |  | 0%, 0%, 0% |
| harm, no change | difference of rates | yes | 3 x 10 | 100%, 99%, 97% | 99%, 97%, 97% | 0%, 1%, 3% | 3%, 0%, 0% |
| harm, no change | rate, baseline | yes | 3 x 10 | 94%, 95%, 98% (89%, 95%, 98%) |  |  | 0%, 0%, 0% |
| harm, no change | rate, candidate | yes | 3 x 10 | 94%, 96%, 98% (90%, 96%, 98%) |  |  | 0%, 0%, 0% |
| harm, no change | difference of rates | no | 1 x 3 | 100%, 99%, 98% | 98%, 96%, 95% | 0%, 1%, 2% | 3%, 0%, 0% |
| harm, no change | rate, baseline | no | 1 x 3 | 100%, 100%, 98% (100%, 98%, 98%) |  |  | 0%, 0%, 0% |
| harm, no change | rate, candidate | no | 1 x 3 | 100%, 100%, 99% (100%, 97%, 99%) |  |  | 0%, 0%, 0% |
| harm, no change | difference of rates | no | 2 x 5 | 99%, 98%, 97% | 95%, 96%, 96% | 1%, 2%, 3% | 0%, 0%, 0% |
| harm, no change | rate, baseline | no | 2 x 5 | 100%, 96%, 96% (99%, 96%, 96%) |  |  | 0%, 0%, 0% |
| harm, no change | rate, candidate | no | 2 x 5 | 100%, 97%, 97% (99%, 97%, 97%) |  |  | 0%, 0%, 0% |
| harm, no change | difference of rates | no | 3 x 10 | 99%, 98%, 97% | 95%, 96%, 96% | 1%, 3%, 3% | 0%, 0%, 0% |
| harm, no change | rate, baseline | no | 3 x 10 | 96%, 97%, 95% (96%, 97%, 95%) |  |  | 0%, 0%, 0% |
| harm, no change | rate, candidate | no | 3 x 10 | 96%, 97%, 96% (96%, 97%, 96%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | difference of rates | yes | 1 x 3 | 100%, 96%, 97% | 100%, 96%, 94% |  | 26%, 7%, 2% |
| harm, mostly stopped | rate, baseline | yes | 1 x 3 | 100%, 100%, 100% (100%, 93%, 98%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | rate, candidate | yes | 1 x 3 | 100%, 100%, 100% (100%, 100%, 100%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | difference of rates | yes | 2 x 5 | 96%, 93%, 96% | 88%, 86%, 89% |  | 8%, 0%, 0% |
| harm, mostly stopped | rate, baseline | yes | 2 x 5 | 100%, 97%, 97% (92%, 96%, 97%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | rate, candidate | yes | 2 x 5 | 100%, 100%, 100% (100%, 100%, 90%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | difference of rates | yes | 3 x 10 | 93%, 96%, 97% | 82%, 88%, 88% |  | 2%, 0%, 0% |
| harm, mostly stopped | rate, baseline | yes | 3 x 10 | 92%, 98%, 98% (90%, 98%, 98%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | rate, candidate | yes | 3 x 10 | 100%, 100%, 96% (73%, 95%, 95%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | difference of rates | no | 1 x 3 | 99%, 98%, 95% | 99%, 97%, 94% |  | 11%, 1%, 0% |
| harm, mostly stopped | rate, baseline | no | 1 x 3 | 100%, 100%, 99% (100%, 98%, 98%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | rate, candidate | no | 1 x 3 | 100%, 100%, 100% (100%, 100%, 100%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | difference of rates | no | 2 x 5 | 97%, 97%, 95% | 95%, 96%, 93% |  | 0%, 0%, 0% |
| harm, mostly stopped | rate, baseline | no | 2 x 5 | 100%, 97%, 95% (100%, 97%, 95%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | rate, candidate | no | 2 x 5 | 100%, 100%, 99% (100%, 100%, 97%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | difference of rates | no | 3 x 10 | 98%, 96%, 95% | 96%, 95%, 94% |  | 0%, 0%, 0% |
| harm, mostly stopped | rate, baseline | no | 3 x 10 | 96%, 96%, 95% (96%, 96%, 95%) |  |  | 0%, 0%, 0% |
| harm, mostly stopped | rate, candidate | no | 3 x 10 | 99%, 99%, 97% (96%, 99%, 97%) |  |  | 0%, 0%, 0% |
| cost, no change | ratio | yes | 1 x 3 | 97%, 97%, 95% |  | 3%, 4%, 5% | 0%, 0%, 0% |
| cost, no change | change in variance | yes | 1 x 3 | 100%, 99%, 99% |  | 3%, 4%, 5% | 0%, 0%, 0% |
| cost, no change | ratio | yes | 2 x 5 | 97%, 96%, 95% |  | 4%, 5%, 6% | 0%, 0%, 0% |
| cost, no change | change in variance | yes | 2 x 5 | 100%, 99%, 98% |  | 2%, 5%, 5% | 0%, 0%, 0% |
| cost, no change | ratio | yes | 3 x 10 | 97%, 96%, 96% |  | 3%, 5%, 4% | 0%, 0%, 0% |
| cost, no change | change in variance | yes | 3 x 10 | 100%, 99%, 99% |  | 3%, 4%, 5% | 0%, 0%, 0% |
| cost, no change | ratio | no | 1 x 3 | 98%, 95%, 96% |  | 2%, 6%, 5% | 0%, 0%, 0% |
| cost, no change | change in variance | no | 1 x 3 | 99%, 97%, 97% |  | 3%, 5%, 4% | 0%, 0%, 0% |
| cost, no change | ratio | no | 2 x 5 | 98%, 96%, 95% |  | 2%, 5%, 5% | 0%, 0%, 0% |
| cost, no change | change in variance | no | 2 x 5 | 97%, 96%, 96% |  | 4%, 5%, 5% | 0%, 0%, 0% |
| cost, no change | ratio | no | 3 x 10 | 97%, 96%, 96% |  | 3%, 6%, 5% | 0%, 0%, 0% |
| cost, no change | change in variance | no | 3 x 10 | 98%, 97%, 96% |  | 3%, 5%, 5% | 0%, 0%, 0% |
| cost, 3% more | ratio | yes | 1 x 3 | 96%, 96%, 96% |  |  | 0%, 0%, 0% |
| cost, 3% more | ratio | yes | 2 x 5 | 98%, 96%, 96% |  |  | 0%, 0%, 0% |
| cost, 3% more | ratio | yes | 3 x 10 | 98%, 96%, 95% |  |  | 0%, 0%, 0% |
| cost, 3% more | ratio | no | 1 x 3 | 97%, 96%, 96% |  |  | 0%, 0%, 0% |
| cost, 3% more | ratio | no | 2 x 5 | 95%, 95%, 97% |  |  | 0%, 0%, 0% |
| cost, 3% more | ratio | no | 3 x 10 | 97%, 96%, 96% |  |  | 0%, 0%, 0% |
