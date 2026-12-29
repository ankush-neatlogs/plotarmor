"""`plotarmor drift`: the production runs in an event file against the certificate in a directory.

The comparison is `plotarmor.drift.compare`. This only finds the runs and the certificate, and says the
result. It writes nothing.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from plotarmor import certificate, passport
from plotarmor.cli import assess
from plotarmor.cli.assess import SCOPE
from plotarmor.cli.records import DirectoryRecords
from plotarmor.contract import Status, Verdict, loads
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


def main(directory: str, events: str, *, days: int, as_json: bool, now_ms: int) -> int:
    """Raises CannotCompare, Unreadable, ContractError or an error of the file system or of SQLite."""
    window = Window(now_ms - days * DAY_MS, now_ms + 1)  # a run that starts just now belongs to it
    found = check(directory, events, window)
    verdict = Verdict.PASS if all(one.verdict is Verdict.PASS for one in found) else Verdict.BLOCK
    if as_json:
        print(json.dumps({
            "schema_version": SCHEMA, "verdict": verdict.value, "directory": directory, "events": events,
            "window": window.to_dict(), "compared": [_as_dict(one) for one in found],
        }, indent=2, allow_nan=False))  # fmt: skip
    else:
        print("\n\n".join(_text(one, days) for one in found))
    return 0 if verdict is Verdict.PASS else 1


def check(directory: str, events: str, window: Window) -> list[Compared]:
    if not (Path(directory) / "records").is_dir():
        raise CannotCompare(f"{directory} holds no records. `plotarmor assess --dir DIR --key FILE` makes them")
    if not Path(events).is_file():
        raise CannotCompare(f"there is no file {events}. Give the file that Armor gets as `events`")
    signed = DirectoryRecords(directory).list(*SCOPE, UnverifiedCertificate, limit=200).records
    if not signed:
        raise CannotCompare(f"{directory} holds no signed certificate. `plotarmor assess --key FILE` signs one")
    names = {item.read_unverified().assessment.agent.name for item in signed}
    works: dict[tuple[str, str, str | None], list[ObservedRun]] = {}
    for run in _runs(events, names, window):
        about = run.start.context
        works.setdefault((about.agent.name, about.agent.version, about.certificate_id), []).append(run)
    return [_compared(directory, signed, runs, window) for _, runs in sorted(works.items(), key=lambda item: str(item[0]))]


def _runs(file: str, names: set[str], window: Window) -> list[ObservedRun]:
    """The production runs of these agents that nobody else started, in the order of their start."""
    mine, elsewhere, other = [], set[str](), 0
    for event in _starts(file):
        assert isinstance(event.body, RunStarted)  # the first event of a run is always its start
        about = event.body.context
        if about.agent.name not in names or about.plane is not Plane.PRODUCTION or about.root_run_id is not None:
            continue
        if event.at_ms is None:
            raise CannotCompare(f"{event.run_id} does not say when it started, so nobody knows if it belongs here")
        if not window.from_ms <= event.at_ms < window.to_ms:
            other += 1
        elif (event.org_id, event.project_id) != SCOPE:
            elsewhere.add(f"{event.org_id}/{event.project_id}")
        else:
            mine.append(event)
    if not mine:
        who, why = " or ".join(sorted(names)), ""
        if elsewhere:
            why = (
                f". Its runs belong to {', '.join(sorted(elsewhere))}, and the certificate to {'/'.join(SCOPE)}. Record "
                f'them with Armor(..., organization="{SCOPE[0]}", project="{SCOPE[1]}")'
            )
        elif other:
            why = f". There are {other} outside this time: choose more --days"
        raise CannotCompare(f"{file} has no production run of {who} in this time{why}")
    store = SqliteEventStore(file)
    try:
        mine.sort(key=lambda event: (event.at_ms or 0, event.run_id))
        return [ObservedRun(tuple(passport.read_work(store, *SCOPE, event.run_id))) for event in mine]
    finally:
        store.close()


def _starts(file: str) -> Iterator[Event]:
    """An event store can only be asked for a run by its id, so this asks the file. Read-only: a file that is
    something else stays as it is."""
    with closing(sqlite3.connect(f"{Path(file).resolve().as_uri()}?mode=ro", uri=True)) as db:
        for (text,) in db.execute("SELECT event FROM events WHERE seq = 1"):
            yield Event.from_dict(loads(text))


def _compared(
    directory: str, signed: Sequence[UnverifiedCertificate], runs: Sequence[ObservedRun], window: Window
) -> Compared:
    running, wanted = runs[-1].start.context.agent, runs[-1].start.context.certificate_id
    records, now = DirectoryRecords(directory), window.to_ms
    try:
        keys = certificate.KeyList.from_dict(loads((Path(directory) / "keys.json").read_bytes()))
    except FileNotFoundError:
        keys = certificate.KeyList(())
    baseline = certificate.resolve(
        signed, keys, now, lambda about: certificate.revocations_of(records, *SCOPE, about, now),
        org_id=SCOPE[0], project_id=SCOPE[1], agent=running, certificate_id=wanted,
    )  # fmt: skip
    if baseline is None:
        return Compared(running, len(runs), None, None)
    answer = baseline.verification
    if answer.usable:  # also whether its evidence is still there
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


__all__ = ["CannotCompare", "Compared", "check", "main"]
