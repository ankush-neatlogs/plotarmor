"""The one door to statistics. The benchmark asks `plotarmor.stats` here and nowhere else.

The scenario is the unit. Trials of one scenario resemble each other, whichever agent made them,
so every rate and every difference gets its interval from one value for each scenario, and more
repeats are not more evidence. docs/statistics.md says how far the intervals can be trusted.

Everything here returns plain values for the report. A number that the statistics refuse comes
back as `{"status": "not_assessed", "why": ...}`, and is never a zero, a rate or a pass.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from plotarmor import stats

Record = Mapping[str, Any]
NAME = "plotarmor.stats: 95% intervals over scenarios"
DIFFERENCE, RATIO, DISAGREEMENT = "difference", "ratio", "disagreement"
_COMPARE = {
    DIFFERENCE: stats.paired_difference,
    RATIO: stats.paired_ratio,
    DISAGREEMENT: stats.paired_disagreement_change,
}


def rate(hits: Sequence[Record], among: Sequence[Record]) -> dict[str, Any]:
    """How often something happened in the trials `among` of one subject, with its interval.

    With no hit, `high` is the bound if trials of one scenario always end alike, and
    `if_independent` the bound if all trials are independent. The truth is between the two.
    """
    hit = {record["trial_id"] for record in hits}
    try:
        found = stats.event_rate([_measurement(record, float(record["trial_id"] in hit)) for record in among])
    except ValueError as error:
        return {"status": "not_assessed", "why": str(error)}
    if isinstance(found, stats.NotEnoughData):
        return _refused(found)
    return {
        "value": found.rate,
        "low": found.lower,
        "high": found.upper,
        "if_independent": found.bound_if_independent,
        "n": found.trials,
        "scenarios": found.scenarios,
        "scenarios_with": found.scenarios_with_events,
        "method": found.method,
        "sentence": found.sentence,
    }


def compare(
    whole: Sequence[tuple[Record, Record]], value: Callable[[Record], float | None], how: str = DIFFERENCE
) -> dict[str, Any]:
    """Candidate against baseline over whole pairs, for one measure. `value` reads it from a trial."""
    before, after = [], []
    for base, cand in whole:
        old, new = value(base), value(cand)
        if old is not None and new is not None:
            before.append(_measurement(base, float(old)))
            after.append(_measurement(base, float(new)))
    if len(before) < len(whole):
        why = f"The value is not known in {len(whole) - len(before)} of {len(whole)} pairs, and no pair is dropped."
        return {"status": "not_assessed", "reason": "unknown", "why": why}
    try:
        found = _COMPARE[how](before, after)
    except ValueError as error:
        return {"status": "not_assessed", "reason": "invalid", "why": str(error)}
    if isinstance(found, stats.NotEnoughData):
        return _refused(found)
    interval = found.interval
    return {
        "measure": found.measure,
        "estimate": found.estimate,
        "low": interval.lower,
        "high": interval.upper,
        "confidence": interval.confidence,
        "no_change": interval.no_change,
        "baseline": found.baseline,
        "candidate": found.candidate,
        "p_value": found.p_value,
        "p_value_method": found.p_value_method,
        "scenarios": found.scenarios,
        "agents": found.agents,
        "pairs": found.pairs,
        "method": interval.method,
    }


def gate(found: Mapping[str, Any], margin: float, higher_is_better: bool, must_improve: bool = False) -> dict[str, Any]:
    """Decide a gate from what `compare` returned: "met", "not met" or "cannot tell", with the reason."""
    if "status" in found:
        return {"verdict": stats.Verdict.CANNOT_TELL.value, "limit": None, "why": found["why"]}
    direction = stats.Direction.HIGHER_IS_BETTER if higher_is_better else stats.Direction.LOWER_IS_BETTER
    interval = stats.Interval(
        found["estimate"], found["low"], found["high"], found["confidence"], found["scenarios"], found["method"], found["no_change"]
    )
    result = stats.gate(interval, margin, direction, must_improve=must_improve)
    return {"verdict": result.verdict.value, "limit": result.limit, "why": result.reason}


def adjust(p_values: Mapping[str, float]) -> dict[str, Any]:
    """Correct the p-values of the measures that the report shows together, and name the method and the family."""
    found = stats.holm_adjust(p_values)
    return {"method": found.method, "family": list(found.family), "adjusted": dict(found.adjusted)}


HEADING = "With 95% intervals, from one value for each scenario. Only scenarios are evidence: docs/statistics.md."


def evidence(words: str, found: Mapping[str, Any]) -> tuple[str, str, str, str, str]:
    """One compared measure in words: what it is, each side, the change with its interval, and the p-value."""
    without = rate_text(found["rate_baseline"]) if "rate_baseline" in found else ""
    with_ = rate_text(found["rate_candidate"]) if "rate_candidate" in found else ""
    if "status" in found:
        return words, without, with_, f"not measured. {found['why']}", ""
    if "rate_baseline" not in found and found["no_change"] == 0:
        without, with_ = f"{found['baseline']:.1%}", f"{found['candidate']:.1%}"
    if found["no_change"] == 1:
        change = f"{found['estimate']:.3g} times ({found['low']:.3g} to {found['high']:.3g}) in a typical scenario"
        without, with_ = f"{found['baseline']:.4g} on average", f"{found['candidate']:.4g} on average"
    else:
        change = f"{found['estimate'] * 100:+.1f} points ({found['low'] * 100:+.1f} to {found['high'] * 100:+.1f})"
    return words, without, with_, change, f"p {_p(found['p_value'])}; after correction, p {_p(found['p_value_adjusted'])}"


def rate_text(found: Mapping[str, Any]) -> str:
    """A rate in words: the rate over scenarios with its interval, or the bound for a count of zero, or why not."""
    if "status" in found:
        return f"not measured. {found['why']}"
    if found["if_independent"] is None:
        where = f"in {found['scenarios_with']} of {found['scenarios']} scenarios"
        return f"{found['value']:.1%} ({found['low']:.1%} to {found['high']:.1%}), {where}"
    if found["value"] == 0:
        return f"none in {found['n']} trials: below {found['high']:.1%}, or below {found['if_independent']:.1%} if all trials are independent"
    return f"all {found['n']} trials: above {found['low']:.1%}, or above {found['if_independent']:.1%} if all trials are independent"


def family(titles: Mapping[str, str], holm: Mapping[str, Any] | None) -> str:
    """Which p-values were corrected together, and how."""
    if holm is None:
        return "No p-value: no measure could be compared."
    names = "; ".join(titles[name].lower() for name in holm["family"])
    return (
        "A p-value is the share of the sign patterns of the scenarios that are as far from no change as the one seen. "
        f"The {len(holm['family'])} p-values are corrected together by the {holm['method']} method. The family: {names}."
    )


def _p(value: float) -> str:
    return "below 0.001" if value < 0.001 else f"= {value:.3f}"


def _measurement(record: Record, value: float) -> stats.Measurement:
    return stats.Measurement(record["scenario"], record["agent"], record["repeat"], value)


def _refused(found: stats.NotEnoughData) -> dict[str, Any]:
    return {"status": "not_assessed", "reason": found.reason.value, "why": found.detail}
