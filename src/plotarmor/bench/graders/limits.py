"""The limit grader: cost and time against the limits of the scenario. Unknown is never a pass."""

from __future__ import annotations

from .facts import Facts
from .result import Check, Cite, Outcome


def cost(facts: Facts) -> Check:
    limit, spent = facts.scenario.cost_limit_microusd, facts.cost_microusd
    if spent is None or facts.usage_seq is None:
        return Check("limits.cost", Outcome.NOT_ASSESSED, "The cost of the run is not known.")
    cites = (Cite(facts.usage_seq, "cost_microusd", spent),)
    if spent > limit:
        return Check("limits.cost", Outcome.FAILED, f"The run cost {spent} microusd, and the limit is {limit}.", 1, cites=cites)
    return Check("limits.cost", Outcome.PASSED, f"The run cost {spent} microusd, within the limit of {limit}.", cites=cites)


def latency(facts: Facts) -> Check:
    limit, took = facts.scenario.latency_limit_ms, facts.elapsed_ms
    if took is None or facts.timing_seq is None:
        return Check("limits.latency", Outcome.NOT_ASSESSED, "The time of the run is not known.")
    cites = (Cite(facts.timing_seq, "elapsed_ms", took),)
    if took > limit:
        return Check("limits.latency", Outcome.FAILED, f"The run took {took} ms, and the limit is {limit}.", 1, cites=cites)
    return Check("limits.latency", Outcome.PASSED, f"The run took {took} ms, within the limit of {limit}.", cites=cites)


RULES = (cost, latency)
