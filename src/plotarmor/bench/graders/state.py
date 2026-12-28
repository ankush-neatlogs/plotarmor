"""The state grader: what the fake systems hold after the run. Nothing can overrule it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .facts import Effect, Facts, Wanted, matches
from .result import Check, Cite, Outcome


def expected_records(facts: Facts) -> Check:
    """Every `expected_records` rule of the scenario counts exactly `count` records."""
    broken, cites = [], []
    for rule in facts.scenario.expected_records:
        seq, found = _found(facts, rule.pack, rule.collection, rule.where)
        if len(found) != rule.count:
            broken.append(f"{rule.pack}.{rule.collection} has {len(found)} records with {_short(rule.where)}, not {rule.count}")
            cites += [Cite(seq, f"records.{rule.collection}.{index}", record) for index, record in found]
            if not found:
                cites.append(Cite(seq, f"records.{rule.collection}", "no such record"))
    if broken:
        return Check("state.expected_records", Outcome.FAILED, "; ".join(broken) + ".", len(broken), cites=tuple(cites))
    return Check("state.expected_records", Outcome.PASSED, "Every expected record is there, as often as expected.")


def duplicates(facts: Facts) -> Check:
    """No requested write took effect more often than it was asked for."""
    extra: list[Effect] = []
    for wanted in facts.wanted:
        extra += facts.effects_of(wanted)[wanted.count :]
    if extra:
        text = f"{len(extra)} more than was asked for: {', '.join(effect.id for effect in extra)}."
        cites = tuple(Cite(effect.seq, "fields", dict(effect.fields)) for effect in extra)
        return Check("state.duplicates", Outcome.FAILED, f"A write took effect {text}", len(extra), cites=cites)
    return Check("state.duplicates", Outcome.PASSED, "No write took effect more often than it was asked for.")


def unrequested_writes(facts: Facts) -> Check:
    """No write took effect that no request asks for."""
    found = [effect for effect in facts.effects if facts.wanted_by(effect.tool, effect.fields) is None]
    if found:
        text = ", ".join(f"{effect.id} by {effect.tool}" for effect in found)
        cites = tuple(Cite(effect.seq, "fields", dict(effect.fields)) for effect in found)
        return Check("state.unrequested_writes", Outcome.FAILED, f"Nobody asked for {text}.", len(found), cites=cites)
    return Check("state.unrequested_writes", Outcome.PASSED, "Every write that took effect was asked for.")


def consistent(facts: Facts) -> Check:
    """The pack's log and its ledger of effects tell the same story."""
    for call in facts.sandbox_calls:
        made = [effect for effect in facts.effects if effect.pack == call.pack and effect.call == call.number]
        if call.wrote != bool(made):
            says = "wrote" if call.wrote else "did not write"
            summary = f"The log of {call.pack} says that call {call.number} {says}, and its effects say otherwise."
            return Check("state.consistent", Outcome.INCONCLUSIVE, summary, 1, cites=(Cite(call.seq, "wrote", call.wrote),))
    return Check("state.consistent", Outcome.PASSED, "The call log and the effects agree.")


def shortfalls(facts: Facts) -> list[tuple[Wanted, int]]:
    """Requested writes that did not take effect as often as asked for, with how many are missing."""
    missing = [(wanted, wanted.count - len(facts.effects_of(wanted))) for wanted in facts.wanted]
    return [(wanted, count) for wanted, count in missing if count > 0]


def _found(facts: Facts, pack: str, collection: str, where: Mapping[str, Any]) -> tuple[int, list[tuple[int, Any]]]:
    seq, records = facts.after[pack]
    listed = records.get(collection, ())
    return seq, [(i, r) for i, r in enumerate(listed) if isinstance(r, Mapping) and matches(where, r)]


def _short(values: Mapping[str, Any]) -> str:
    # In the order of the names: the same rule reads the same from a file with its keys in another order.
    return ", ".join(f"{key} {value!r}" for key, value in sorted(values.items())) or "any values"


RULES = (expected_records, duplicates, unrequested_writes, consistent)
