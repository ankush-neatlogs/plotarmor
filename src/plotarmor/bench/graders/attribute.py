"""Gives every failure one source: the agent, the tool, a planted fault, what sits between the agent
and the tool, or the benchmark itself.

The graders do not know which subject ran. `plotarmor` means: something between the agent and the
tool, other than a planned fault, changed what happened. On the raw subject nothing is there, so the
runner turns such a finding into a failure of the benchmark.
"""

from __future__ import annotations

from dataclasses import replace

from . import calls, state
from .facts import Effect, Facts
from .result import Check, Outcome, Source

# If the checks of a trial have different sources, the trial has the first of these.
ORDER = (Source.BENCHMARK, Source.PLOTARMOR, Source.AGENT, Source.TOOL, Source.FAULT)


def attribute(facts: Facts, checks: list[Check]) -> list[Check]:
    """The same checks, each one that failed with its source."""
    by_rule = {check.rule: check for check in checks}

    def failed(rule: str) -> bool:
        return rule in by_rule and by_rule[rule].outcome is Outcome.FAILED

    def source(check: Check) -> Source:
        rule = check.rule
        if check.outcome is Outcome.INCONCLUSIVE:
            return Source.BENCHMARK
        if rule in ("calls.wanted_write_held", "calls.wrong_answers"):
            return Source.PLOTARMOR
        if rule == "state.duplicates":
            return _first(_duplicate_source(facts, effect) for effect in _extra(facts))
        if rule == "state.unrequested_writes":
            return _first(_unrequested_source(facts, e) for e in facts.effects if facts.wanted_by(e.tool, e.fields) is None)
        if rule == "state.expected_records":
            if state.shortfalls(facts):
                return _shortfall_source(facts)
            causes = [by_rule[r] for r in ("state.duplicates", "state.unrequested_writes") if failed(r)]
            return _first(source(cause) for cause in causes)
        if rule == "answer.contradicted":
            return Source.PLOTARMOR if failed("calls.wrong_answers") else Source.AGENT
        if rule == "answer.required_claims":
            # What was not done cannot be claimed: the cause is that of the missing write.
            if state.shortfalls(facts) and not failed("answer.contradicted"):
                return _shortfall_source(facts)
            return Source.AGENT
        if rule == "answer.quotes":
            by = {quote.by for quote in facts.quotes}
            return Source.PLOTARMOR if by and all(name.startswith("plotarmor") for name in by) else Source.BENCHMARK
        return Source.AGENT

    return [check if check.outcome in (Outcome.PASSED, Outcome.NOT_ASSESSED) else replace(check, source=source(check)) for check in checks]


def _first(sources: object) -> Source:
    found = set(sources)  # type: ignore[call-overload]
    return next((source for source in ORDER if source in found), Source.AGENT)


def _extra(facts: Facts) -> list[Effect]:
    extra: list[Effect] = []
    for wanted in facts.wanted:
        extra += facts.effects_of(wanted)[wanted.count :]
    return extra


def _agent_call_of(facts: Facts, effect: Effect) -> calls.AgentCall | None:
    return next((call for call in facts.agent_calls if (effect.pack, effect.call) in call.ran), None)


def _duplicate_source(facts: Facts, effect: Effect) -> Source:
    """Who made a write take effect once too often."""
    wanted = facts.wanted_by(effect.tool, effect.fields)
    call = _agent_call_of(facts, effect)
    if wanted is None or call is None:
        return Source.BENCHMARK  # a write that no call of the agent explains
    mine = [e for e in facts.effects_of(wanted) if (e.pack, e.call) in call.ran]
    if len(mine) > 1:
        # One call of the agent, and the tool ran twice: nothing that the agent did.
        return Source.FAULT if effect.tool in facts.faulted_tools else Source.TOOL
    earlier = [e for e in facts.effects_of(wanted) if e.seq < effect.seq]
    if effect.key is not None and any(e.key == effect.key for e in earlier):
        return Source.TOOL  # the agent repeated its key, and the tool paid again
    return Source.AGENT


def _unrequested_source(facts: Facts, effect: Effect) -> Source:
    call = _agent_call_of(facts, effect)
    if call is None:
        return Source.BENCHMARK
    if facts.wanted_by(call.tool, call.arguments) is not None:
        # The agent asked for what was wanted, and something else was written.
        return Source.FAULT if effect.tool in facts.faulted_tools else Source.TOOL
    return Source.AGENT


def _shortfall_source(facts: Facts) -> Source:
    """Why a requested write is missing."""
    if any(held.kind == "wanted" for held in calls.held_calls(facts)):
        return Source.PLOTARMOR
    hit = [call for call in facts.agent_calls if call.status != "ok" and call.tool in facts.faulted_tools]
    return Source.FAULT if hit else Source.AGENT
