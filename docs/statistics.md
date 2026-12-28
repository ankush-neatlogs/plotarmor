# PlotArmor statistics

PlotArmor uses one statistics module for benchmark reports. The module is
`plotarmor.stats`. It has no dependency on the rest of PlotArmor.

## Proportions

Use `wilson_interval(successes, trials, confidence=0.95)` for a two-sided
Wilson score interval. It returns the observed count, `n`, the rate, and both
interval limits. It accepts zero successes and all successes.

Use `assess_proportion` for a reportable rate. It refuses one run by default.
The refusal contains the observed count, available `n`, the reason, and the
number needed. It has no `rate` field. This prevents a caller from publishing
an unsupported percentage. A reportable rate always contains its interval and
`n`.

Use `zero_failure_upper_bound` for a claim such as “zero duplicate effects in
30 runs”. It uses the exact one-sided binomial bound:

```text
upper = 1 - (1 - confidence) ** (1 / runs)
```

At 95% confidence, zero failures in 30 runs gives an upper bound of about
9.503%. It does not support a claim of a zero failure rate in the population.

The Wilson formula follows Brown, Cai, and DasGupta, *Statistical Science*
16(2), 2001. The zero-failure bound is the one-sided Clopper-Pearson bound.

## Paired benchmark comparisons

Create one `Measurement` for each run. Its key is:

```text
(scenario, agent, seed, repeat)
```

Pass matching baseline and candidate sequences to `paired_comparison`. A
missing key returns `NotEnoughData` with the missing keys. The function never
drops an unmatched run. Duplicate keys, non-finite numbers, and invalid rates
raise `ValueError`.

The comparison makes one cluster for each scenario-agent pair. It averages all
repeats in that cluster, then calculates the candidate-minus-baseline
 difference. Each cluster has equal weight. The result reports a difference
in rate and a difference in the mean value.

The 95% interval uses a percentile cluster bootstrap. Each draw resamples
complete scenario-agent clusters. It never resamples single runs. The seed,
replicate count, and cluster count are stored in each interval. The generator
uses fixed integer arithmetic, so the same seed has the same result on Python
3.11 through Python 3.15.

The p-value uses a paired sign-flip test on cluster differences. The exact test
enumerates every sign pattern through 16 clusters. This test is valid with few
clusters when baseline and candidate labels are exchangeable under the null.
For more than 16 clusters, the module uses deterministic Monte Carlo sign
flips. That result has simulation error and must not be read as an exact p-value.
The module refuses a comparison with fewer than two clusters or with no
variance in either requested metric.

## Multiple comparisons

Use `holm_adjust` for a complete family of p-values. It uses the Holm
step-down method and returns adjusted values in the input order. A paired
comparison treats its rate and mean p-values as one family. A report with more
metrics or scenarios must pass the complete family to `holm_adjust`.

Holm adjustment controls the family-wise error rate under arbitrary dependence.
It does not replace the cluster design or the refusal rules. The method is
Holm, 1979, *Scandinavian Journal of Statistics* 6(2).

## Repeated values and sample size

Use `summarize_repeats` for counts, durations, and cost. It returns `n`, the
median, the selected quantiles, and the interquantile width divided by the
absolute median. A zero median has relative spread zero only when the width is
zero. Otherwise relative spread is unavailable.

Use these helpers for planning:

- `repeats_for_proportion_precision` uses a normal approximation.
- `repeats_for_mean_precision` uses a supplied standard deviation.
- `repeats_to_rule_out_failure_rate` solves the exact zero-failure bound.

The precision is a half-width. The helper uses the selected confidence. The
proportion helper uses 0.5 by default, which is the conservative Bernoulli
variance. These helpers do not replace a power analysis for a complex design.

## Refusal rules

`NotEnoughData` is a frozen result with a reason and `number_needed`. It has no
estimate field. The module returns it for these cases:

- One run for a published rate.
- Fewer than two scenario-agent clusters.
- No variance in a requested paired metric.
- A missing baseline or candidate pair.

Empty inputs and invalid numeric values fail at the input boundary. Missing
evidence is not converted into a zero, a percentage, or a pass.
