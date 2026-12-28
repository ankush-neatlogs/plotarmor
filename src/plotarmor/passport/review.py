"""Looks at finished passports: is one still what its events say, and do all runs of a window have one."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from plotarmor.contract import RunResult, Status
from plotarmor.passport.finalize import Receipts, finalize
from plotarmor.schema import Check, ContractError, Event, Passport, SectionName, SectionState

SHOWN = 20  # an assessment names all runs, so a check needs to show only some


def differences(
    passport: Passport,
    events: Iterable[Event],
    *,
    result: RunResult | None = None,
    receipts: Receipts | None = None,
) -> tuple[str, ...]:
    """Make the passport again from the same input, and name the fields that differ. Empty: it is right.

    Events that arrived later are named as `late_events` and otherwise left out: they do not change
    what was known when the passport became final.
    """
    if not passport.final:
        raise ContractError("passport", "is still open")
    events = list(events)
    in_time = [e for e in events if e.run_id != passport.run_id or e.seq <= passport.last_seq]
    again = finalize(
        in_time, passport.run_id, result=result, receipts=receipts, certificate_id=passport.certificate_id
    )
    old, new = passport.to_dict(), again.to_dict()
    late = ("late_events",) if len(in_time) < len(events) else ()
    return tuple(name for name in old if old[name] != new[name]) + late


def check_passports(passports: Sequence[Passport], run_ids: Sequence[str]) -> tuple[Check, ...]:
    """The checks of the claim `passport`: every run has a final passport, and no section of any has a
    gap or a conflict. `run_ids` are the covered runs of the window with their sub-agents."""
    by_run = {passport.run_id: passport for passport in passports}
    if len(by_run) != len(passports) or not by_run.keys() <= set(run_ids):
        raise ContractError("passports", "repeat a run or have one that is not in run_ids")
    absent = [run_id for run_id in run_ids if run_id not in by_run or not by_run[run_id].final]
    final = [by_run[run_id] for run_id in run_ids if run_id not in absent]
    out = [_final(final, absent)]
    if final:
        out += [_section(name, final) for name in SectionName]
    return tuple(out)


def _final(final: Sequence[Passport], absent: Sequence[str]) -> Check:
    name = "passport.final"
    if absent or not final:
        missing = _some([f"the final passport of {run_id}" for run_id in absent]) or ("a run",)
        text = f"{len(absent)} of {len(final) + len(absent)} runs have no final passport."
        return Check(name, None, Status.NOT_ASSESSED, text, (), missing)
    refs = [ref for passport in final for section in passport.sections for ref in section.evidence[:1]]
    if not refs:  # each section of each run is missing, and that is reported below
        text = "The passports hold no evidence."
        return Check(name, None, Status.NOT_ASSESSED, text, (), ("any evidence of the runs",))
    return Check(
        name, None, Status.MET, f"All {len(final)} runs have a final passport.", tuple(refs[:SHOWN])
    )


def _section(name: SectionName, passports: Sequence[Passport]) -> Check:
    found = [(p.run_id, section) for p in passports for section in p.sections if section.name is name]
    counts: dict[str, int] = {}
    for _, section in found:
        counts[section.state.value] = counts.get(section.state.value, 0) + 1
    check = f"passport.{name}"
    conflicting = [item for item in found if item[1].state is SectionState.CONFLICTING]
    if conflicting:
        refs = tuple(ref for _, section in conflicting for ref in section.evidence)[:SHOWN]
        text = f"The records of {len(conflicting)} runs conflict, first in {conflicting[0][0]}."
        return Check(check, None, Status.INCONCLUSIVE, text, refs, (), counts)
    lacking = [(run_id, text) for run_id, section in found for text in section.missing]
    if lacking:
        text = f"The record is incomplete in {counts[SectionState.MISSING.value]} of {len(found)} runs."
        missing = _some([f"{what} ({run_id})" for run_id, what in lacking])
        return Check(check, None, Status.NOT_ASSESSED, text, (), missing, counts)
    refs = tuple(ref for _, section in found for ref in section.evidence[:1])[:SHOWN]
    return Check(check, None, Status.MET, f"On record in all {len(found)} runs.", refs, (), counts)


def _some(items: Sequence[str]) -> tuple[str, ...]:
    rest = len(items) - SHOWN
    return tuple(items[:SHOWN]) + ((f"and {rest} more",) if rest > 0 else ())
