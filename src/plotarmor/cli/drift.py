"""`plotarmor drift`: the production runs in an event file against the certificate in a directory.

The comparison is `plotarmor.drift.compare`. This finds the runs and the certificate, then stores each report in the directory.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from plotarmor import certificate, passport
from plotarmor.cli import assess
from plotarmor.cli.records import DirectoryRecords, scope_for
from plotarmor.cli.snapshot import snapshot
from plotarmor.contract import ContractError, Status, Verdict, loads
from plotarmor.drift import ObservedRun, compare
from plotarmor.runtime import SqliteEventStore
from plotarmor.schema import (
    AgentVersion,
    DriftReport,
    Event,
    Plane,
    RunStarted,
    UnverifiedCertificate,
    Verification,
    VerificationState,
    Window,
)
from plotarmor.schema.results import named

SCHEMA = "plotarmor.drift-check/v1"
DAY_MS = 24 * 60 * 60 * 1000


class CannotCompare(Exception):
    """Nothing was compared. The message says why and what to do."""


@dataclass(frozen=True, slots=True)
class Compared:
    """One version of the agent, with one certificate. `report` is None if that one cannot be used."""

    agent: AgentVersion
    runs: int
    certificate: Verification | None
    report: DriftReport | None

    @property
    def verdict(self) -> Verdict:
        """What is not known is no pass, as in every claim of a window."""
        met = self.report is not None and all(check.status is Status.MET for check in self.report.checks)
        return Verdict.PASS if met else Verdict.BLOCK


@dataclass(frozen=True, slots=True)
class Found:
    """What an event file holds for a certificate."""

    runs: tuple[ObservedRun, ...]
    unknown: tuple[str, ...]  # runs whose events are not whole, so that nobody can say whose they were
    elsewhere: dict[str, int]  # runs of this agent under other projects
    outside: int  # runs of this agent before or after the time


def main(directory: str, events: str, *, days: int, as_json: bool, now_ms: int) -> int:
    """Raises CannotCompare, Unreadable, ContractError or an error of the file system or of SQLite."""
    window = Window(now_ms - days * DAY_MS, now_ms + 1)  # a run that starts just now belongs to it
    compared, found = check(directory, events, window)
    project_scope = scope_for(directory)
    made: list[Compared] = []
    for one in compared:
        if one.report is None:
            made.append(one)
            continue
        report = named(replace(one.report, created_at_ms=now_ms), "report_id", "drift")
        try:
            DirectoryRecords(directory).put(*project_scope, report)
        except OSError as exc:  # the comparison stands, also where the certificate is kept read-only
            _note(f"the report was not stored in {directory}: {exc.strerror or type(exc).__name__}")
        made.append(replace(one, report=report))
    compared = made
    passed = not found.unknown and all(one.verdict is Verdict.PASS for one in compared)
    verdict = Verdict.PASS if passed else Verdict.BLOCK
    for project, count in sorted(found.elsewhere.items()):
        _note(f"runs of this agent under {project}, not compared: {count}. The certificate is for {'/'.join(project_scope)}")
    if found.outside:
        _note(f"runs of this agent outside the {days} days, not compared: {found.outside}")
    if as_json:
        print(json.dumps({
            "schema_version": SCHEMA, "verdict": verdict.value, "directory": directory, "events": events,
            "window": window.to_dict(), "compared": [_as_dict(one) for one in compared],
            "unknown_runs": list(found.unknown),
            "not_compared": {"other_projects": found.elsewhere, "outside_window": found.outside},
        }, indent=2, allow_nan=False))  # fmt: skip
    else:
        print("\n\n".join([*(_text(one, days) for one in compared), *_unknown(found.unknown)]))
    return 0 if passed else 1


def check(directory: str, events: str, window: Window) -> tuple[list[Compared], Found]:
    if not (Path(directory) / "records").is_dir():
        raise CannotCompare(f"{directory} holds no records. `plotarmor assess --dir DIR --key FILE` makes them")
    if not Path(events).is_file():
        raise CannotCompare(f"there is no file {events}. Give the file that Armor gets as `events`")
    project_scope = scope_for(directory)
    signed = DirectoryRecords(directory).every(*project_scope, UnverifiedCertificate)
    if not signed:
        raise CannotCompare(f"{directory} holds no signed certificate. `plotarmor assess --key FILE` signs one")
    names = {item.read_unverified().assessment.agent.name for item in signed}
    with snapshot(events) as copy:
        found = _find(copy, names, window, project_scope)
    if not found.runs and not found.unknown:
        raise CannotCompare(_nothing(events, names, found, project_scope))
    works: dict[tuple[str, str, str | None], list[ObservedRun]] = {}
    for run in found.runs:
        about = run.start.context
        works.setdefault((about.agent.name, about.agent.version, about.certificate_id), []).append(run)
    in_order = sorted(works.items(), key=lambda item: str(item[0]))
    return [_compared(directory, signed, runs, window, project_scope) for _, runs in in_order], found


def _find(file: Path, names: set[str], window: Window, project_scope: tuple[str, str]) -> Found:
    """The production runs of these agents that nobody else started, in the order of their start. A run of this
    project whose start cannot be read may be one of them, so it is `unknown` and not left out."""
    mine: list[Event] = []
    unknown: list[str] = []
    elsewhere: Counter[str] = Counter()
    outside = 0
    for found_scope, run_id, first in _firsts(file):
        if first is None or not isinstance(first.body, RunStarted):
            # What is left of it can still show that it started before the time.
            early = first is not None and first.at_ms is not None and first.at_ms < window.from_ms
            if found_scope == project_scope and not early:
                unknown.append(run_id)
            continue
        about = first.body.context
        if about.agent.name not in names or about.plane is not Plane.PRODUCTION or about.root_run_id is not None:
            continue
        inside = first.at_ms is not None and window.from_ms <= first.at_ms < window.to_ms
        if found_scope != project_scope:
            elsewhere["/".join(found_scope)] += inside
        elif first.at_ms is None:
            unknown.append(run_id)
        elif inside:
            mine.append(first)
        else:
            outside += 1
    runs = []
    store = SqliteEventStore(file)
    try:
        for event in sorted(mine, key=lambda event: event.run_id):
            try:
                runs.append(ObservedRun(tuple(passport.read_work(store, *project_scope, event.run_id))))
            except ValueError:  # a later event cannot be read
                unknown.append(event.run_id)
    finally:
        store.close()
    return Found(tuple(runs), tuple(sorted(unknown)), {k: n for k, n in sorted(elsewhere.items()) if n}, outside)


def _firsts(file: Path) -> Iterator[tuple[tuple[str, str], str, Event | None]]:
    """The first event that is there of every run, or None if it cannot be read. An event store can only be
    asked for a run by its id, so this asks the file."""
    query = (
        "SELECT org_id, project_id, run_id, event FROM events AS e WHERE seq = (SELECT MIN(seq) FROM events "
        "WHERE org_id = e.org_id AND project_id = e.project_id AND run_id = e.run_id)"
    )
    with closing(sqlite3.connect(file)) as db:
        for org_id, project_id, run_id, text in db.execute(query):
            try:
                first = Event.from_dict(loads(text))
            except ContractError:
                first = None
            yield (org_id, project_id), run_id, first


def _nothing(file: str, names: set[str], found: Found, project_scope: tuple[str, str]) -> str:
    said = f"{file} has no production run of {' or '.join(sorted(names))} in this time"
    if found.elsewhere:
        return (
            f"{said}. Its runs belong to {', '.join(found.elsewhere)}, and the certificate to {'/'.join(project_scope)}. Record "
            f'them with Armor(..., organization="{project_scope[0]}", project="{project_scope[1]}")'
        )
    return f"{said}. There are {found.outside} outside this time: choose more --days" if found.outside else said


def _compared(
    directory: str, signed: Sequence[UnverifiedCertificate], runs: Sequence[ObservedRun], window: Window,
    project_scope: tuple[str, str],
) -> Compared:
    running, wanted = runs[-1].start.context.agent, runs[-1].start.context.certificate_id
    records, now = DirectoryRecords(directory), window.to_ms
    try:
        keys = certificate.KeyList.from_dict(loads((Path(directory) / "keys.json").read_bytes()))
    except FileNotFoundError:
        keys = certificate.KeyList(())
    baseline = certificate.resolve(
        signed, keys, now, lambda about: certificate.revocations_of(records, *project_scope, about, now),
        org_id=project_scope[0], project_id=project_scope[1], agent=running, certificate_id=wanted,
    )  # fmt: skip
    if baseline is None:
        return Compared(running, len(runs), None, None)
    answer = baseline.verification
    if answer.usable or answer.state is VerificationState.REVOCATION_UNKNOWN:
        # It also looks if the evidence is still there, and says what is wrong with the revocations.
        answer = assess.verify(directory, baseline.signed.certificate_id) or answer
    if answer.state is VerificationState.NOT_CHECKED:
        raise CannotCompare(answer.reason)
    if baseline.certificate is None or not answer.usable:
        return Compared(running, len(runs), answer, None)
    if baseline.certificate.assessment.agent.name != running.name:
        raise CannotCompare(f"{runs[-1].run_id} names a certificate of another agent")
    return Compared(running, len(runs), answer, compare(baseline.certificate, running, runs, window))


# --- What a person reads -------------------------------------------------------------------------------


_MARKS = {Status.MET: "ok", Status.NOT_MET: "DRIFT"}


def _note(text: str) -> None:
    print(f"plotarmor: drift: note: {text}", file=sys.stderr)


def _runs(count: int) -> str:
    return "1 run is" if count == 1 else f"{count} runs are"


def _unknown(runs: Sequence[str]) -> list[str]:
    if not runs:
        return []
    shown = "\n".join(f"  {run_id}" for run_id in runs[:20]) + (f"\n  and {len(runs) - 20} more" if len(runs) > 20 else "")
    return [
        f"BLOCK: {_runs(len(runs))} not whole: the start or another event is missing or cannot be read. Nobody can say "
        f"what {'it' if len(runs) == 1 else 'they'} did, or for which agent. What is not known is no pass.\n{shown}"
    ]


def _text(one: Compared, days: int) -> str:
    who = f"{one.agent.name}, version {one.agent.version},"
    runs = f"{one.runs} production {'run' if one.runs == 1 else 'runs'} in {days} {'day' if days == 1 else 'days'}"
    if one.report is None:
        why = one.certificate.reason if one.certificate else "Nobody we know signed one for it."
        return f"BLOCK: {who} has no certificate to compare with. {why}\n{runs}."
    if one.report.drifted:
        said = "is not what was tested."
    elif one.verdict is Verdict.PASS:
        said = "is what was tested."
    else:
        said = "cannot be compared in full. What is not known is no pass."
    assert one.certificate is not None and one.certificate.expires_at_ms is not None
    until = datetime.fromtimestamp(one.certificate.expires_at_ms / 1000, UTC).date().isoformat()
    kind = "certificate" if one.certificate.certified else "baseline, which is no certificate,"
    lines = [f"{one.verdict}: {who} {said}", f"{runs}, compared with the {kind} {one.report.certificate_id}, valid until {until}.", ""]
    for item in sorted(one.report.checks, key=lambda item: item.status is Status.MET):
        name = item.check.removeprefix("drift.").replace("_", " ") + (f" ({item.subject})" if item.subject else "")
        missing = f" Missing: {'; '.join(item.missing[:3])}." if item.missing else ""
        lines += assess._wrapped(f"  {_MARKS.get(item.status, 'open'):<6}{name}: ", f"{item.summary}{missing}")
        if item.status is Status.NOT_MET:
            lines += [f"        In {ref.run_id}, event {ref.record_id}" for ref in item.evidence[:2]]
    return "\n".join(lines)


def _as_dict(one: Compared) -> dict[str, Any]:
    return {
        "agent": one.agent.to_dict(),
        "verdict": one.verdict.value,
        "runs": one.runs,
        "certificate": None if one.certificate is None else one.certificate.to_dict(),
        "report": None if one.report is None else one.report.to_dict(),
    }


__all__ = ["CannotCompare", "Compared", "Found", "check", "main"]
