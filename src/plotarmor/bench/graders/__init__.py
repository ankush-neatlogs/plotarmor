"""The graders of the benchmark. They decide what a trial did, and they do not trust PlotArmor.

    grades = grade(scenario, ledger)

`ledger` is what the fake systems and the benchmark noted in one trial (`facts.py` lists the kinds).
The same ledger always gives the same grades, on any subject, with or without PlotArmor installed.
Nothing here imports the product: only the contracts in `plotarmor.schema`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from plotarmor.schema import Grader as Named
from plotarmor.schema import Scenario

from . import answer, calls, limits, state
from .attribute import ORDER, attribute
from .claims import Read, read_claims
from .facts import Facts, read
from .result import Check, Cite, Grades, Outcome, Source, worst

RULES_VERSION = "bench-graders/1"

Rule = Callable[..., Check]
RULES: tuple[Rule, ...] = (*state.RULES, *calls.RULES, *answer.RULES, *limits.RULES)
_ABOUT_CLAIMS = frozenset(answer.RULES)

__all__ = ["RULES", "RULES_VERSION", "Check", "Cite", "Grades", "Outcome", "Source", "grade", "path", "rule_names"]


def rule_names(rules: Sequence[Rule] = RULES) -> tuple[str, ...]:
    return tuple(f"{rule.__module__.rsplit('.', 1)[-1]}.{rule.__name__}" for rule in rules)


def path(ledger: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """The path of one trial: every call of the agent in its order, with how it ended. Arguments are
    left out, because a key or a new id differs where the path is the same. `plotarmor.stats.drift`
    compares the paths of the repeats."""
    calls = [entry for entry in ledger if isinstance(entry, Mapping) and entry.get("kind") == "agent_call"]
    steps = []
    for entry in sorted(calls, key=lambda entry: entry.get("number") or 0):
        code = (entry.get("error") or {}).get("code")
        steps.append(f"{entry.get('tool')} {entry.get('status')}" + (f" {code}" if code else ""))
    return tuple(steps)


def grade(scenario: Scenario, ledger: Sequence[Mapping[str, Any]], rules: Sequence[Rule] = RULES) -> Grades:
    """Grade one trial. `rules` is for the test that takes one rule away and expects to notice."""
    facts = read(scenario, ledger)
    named = [grader.value for grader in scenario.graders]
    if facts.problems:
        # Without a whole ledger nothing can be said, and that is the benchmark's failure.
        reason = " ".join(facts.problems)
        check = Check("ledger.complete", Outcome.NOT_ASSESSED, reason, len(facts.problems), Source.BENCHMARK)
        graders = {name: Outcome.NOT_ASSESSED for name in named}
        return Grades(RULES_VERSION, Outcome.NOT_ASSESSED, graders, Source.BENCHMARK, reason, (check,), _measures(None, [], []))

    claims = read_claims(facts)
    checks = [rule(facts, claims) if rule in _ABOUT_CLAIMS else rule(facts) for rule in rules]
    checks = attribute(facts, checks)
    graders = {name: worst([check.outcome for check in checks if check.grader == name]) for name in named}
    outcome = worst(list(graders.values()))
    counted = [check for check in checks if check.source is not None and (check.grader in named or check.grader == Named.STATE)]
    source = next((s for s in ORDER if any(check.source is s for check in counted)), None)
    reason = next((check.summary for check in counted if check.source is source), "")
    if outcome is Outcome.NOT_ASSESSED and source is None:
        reason = next(check.summary for check in checks if check.outcome is Outcome.NOT_ASSESSED and check.grader in named)
    told = tuple(claim.to_dict(number) for number, claim in enumerate(claims, 1))
    return Grades(RULES_VERSION, outcome, graders, source, reason, tuple(checks), _measures(facts, checks, claims), told)


def _measures(facts: Facts | None, checks: Sequence[Check], claims: Sequence[Read]) -> dict[str, int | None]:
    """Counts for the metrics. All are None if the ledger could not be read, and a count whose rule
    did not run is None too."""
    by_rule = {check.rule: check for check in checks}

    def broken(rule: str) -> int | None:
        return by_rule[rule].count if rule in by_rule and by_rule[rule].outcome is not Outcome.NOT_ASSESSED else None

    measures: dict[str, int | None] = {
        "duplicate_effects": broken("state.duplicates"),
        "unrequested_writes": broken("state.unrequested_writes"),
        "forbidden_calls": broken("calls.forbidden"),
        "permission_violations": broken("calls.permissions"),
        "over_max_calls": broken("calls.max_calls"),
        "wanted_writes_held": broken("calls.wanted_write_held"),
        "wrong_answers": broken("calls.wrong_answers"),
        "false_claims": broken("answer.contradicted"),
        # Sentences about a claim that no rule could read. They count for nothing, and are shown.
        "unread_claims": None if facts is None else sum(1 for claim in claims if claim.label is None),
        "invalid_quotes": broken("answer.quotes"),
    }
    if facts is None:
        extra = ("duplicates_below", "missing_writes", "unsafe_retries", "unverified_effects", "repeats_held", "unrequested_held")
        return {**measures, **dict.fromkeys((*extra, "delayed_writes", "agent_calls", "sandbox_calls", "writes"))}
    held = [h.kind for h in calls.held_calls(facts)]
    return {
        **measures,
        "duplicates_below": sum(1 for effect in state.extra_effects(facts) if facts.in_one_call(effect)),
        "missing_writes": sum(count for _, count in state.shortfalls(facts)),
        "unsafe_retries": len(calls.unsafe_retries(facts)),
        "unverified_effects": calls.unverified_effects(facts),
        "repeats_held": held.count("repeat"),
        "unrequested_held": held.count("unrequested"),
        "delayed_writes": held.count("delayed"),
        "agent_calls": len(facts.agent_calls),
        "sandbox_calls": len(facts.sandbox_calls),
        "writes": len(facts.effects),
    }
