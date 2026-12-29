"""`plotarmor passport`: say what one recorded run shows in plain words."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from plotarmor import passport as passports
from plotarmor.contract import ContractError, RunResult, Status, canonical_json
from plotarmor.engine import check_run
from plotarmor.runtime import SqliteEventStore, read_work, to_run
from plotarmor.schema import Delegation, EffectsRead, Event, Message, Passport, RunStarted, ToolCall


class CannotShow(Exception):
    """The file does not contain a run that can be shown."""


def main(file: str, run_id: str | None, *, out: Callable[[str], None] = print) -> int:
    path = Path(file)
    if not path.is_file():
        raise CannotShow(f"there is no file {file}")
    try:
        with closing(SqliteEventStore(path)) as store:
            found = _runs(path)
            if run_id is None:
                if not found:
                    raise CannotShow(f"{file} has no recorded runs")
                org_id, project_id, run_id = found[-1]
            else:
                places = [place for place in found if place[2] == run_id]
                if not places:
                    raise CannotShow(f"{file} has no run {run_id}")
                org_id, project_id, _ = places[0]
            work = tuple(read_work(store, org_id, project_id, run_id))
            if not work or not isinstance(work[0].body, RunStarted):
                raise CannotShow(f"{file} has no readable start for run {run_id}")
            result = _result(work)
            actions = passports.action_receipts(event for event in work if event.run_id == run_id)
            found_passport = passports.finalize(
                work, run_id, result=result, receipts=passports.Receipts(actions)
            )
    except (sqlite3.Error, ValueError, TypeError) as exc:
        raise CannotShow(f"{file} cannot be read as an event file of PlotArmor: {exc}") from exc
    out(_text(found_passport, work, result))
    return 0


def _runs(file: Path) -> list[tuple[str, str, str]]:
    query = (
        "SELECT org_id, project_id, run_id FROM events WHERE seq = "
        "(SELECT MIN(seq) FROM events AS first WHERE first.org_id = events.org_id "
        "AND first.project_id = events.project_id AND first.run_id = events.run_id) "
        "ORDER BY (SELECT json_extract(first_event.event, '$.at_ms') FROM events AS first_event "
        "WHERE first_event.org_id = events.org_id AND first_event.project_id = events.project_id "
        "AND first_event.run_id = events.run_id AND first_event.seq = 1)"
    )
    with closing(sqlite3.connect(file)) as db:
        return [(org_id, project_id, run_id) for org_id, project_id, run_id in db.execute(query)]


def _result(work: tuple[Event, ...]) -> RunResult | None:
    try:
        return check_run(to_run(work))
    except (ContractError, LookupError, TypeError, ValueError):
        return None


class _MemoryEvents:
    """The earlier events interface needed by `to_run` for replayed writes."""

    def __init__(self, events: tuple[Event, ...]) -> None:
        self.events = events

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> tuple[Event, ...]:
        return tuple(
            event for event in self.events
            if (event.org_id, event.project_id, event.run_id) == (org_id, project_id, run_id)
            and event.seq > after_seq
        )


def _text(found: Passport, work: tuple[Event, ...], result: RunResult | None) -> str:
    start = next(event.body for event in work if isinstance(event.body, RunStarted))
    assert isinstance(start, RunStarted)
    requests = start.context.requests
    reads = [event.body for event in work if isinstance(event.body, EffectsRead)]
    lines = [
        f"Passport: {found.run_id}",
        f"Agent: {found.agent.name}, version {found.agent.version}",
        "",
        "What was asked",
        _asked(requests),
        "",
        "What the agent did",
        _did(found.run_id, start.context.agent.name, work),
    ]
    if result is not None:
        findings = getattr(result, "findings", ())
        met = [finding.summary for finding in findings if finding.status is Status.MET]
        open_ = [finding.summary for finding in findings if finding.status is not Status.MET]
        lines += ["", "What is proven", *(f"- {item}" for item in met)]
        missing_lines = [f"- {item}" for item in open_] or ["Nothing."]
        lines += ["", "What is missing", *missing_lines]
    else:
        lines += ["", "What is proven", "Nothing. The run has no complete result.", "", "What is missing"]
        missing = [item for section in found.sections for item in section.missing]
        lines.extend(f"- {item}" for item in dict.fromkeys(missing))
    if reads:
        lines += ["", f"The target system was read back for {len(reads[-1].tools)} tool(s)."]
    return "\n".join(lines)


def _asked(requests: tuple[Any, ...] | None) -> str:
    if requests is None:
        return "The request is not on record."
    if not requests:
        return "Nothing was requested."
    return "The request is on record: " + "; ".join(
        canonical_json({name: getattr(request, name) for name in ("id", "source", "tool", "fields", "count")})
        for request in requests
    )


def _did(root_run_id: str, agent_name: str, work: tuple[Event, ...]) -> str:
    own = [event.body for event in work if event.run_id == root_run_id and isinstance(event.body, ToolCall)]
    lines = [f"{agent_name} made {_calls(len(own))}."]
    for event in work:
        if event.run_id != root_run_id or not isinstance(event.body, Delegation):
            continue
        child = [item for item in work if item.run_id == event.body.child_run_id]
        if not child:
            lines.append(f"Its helper {event.body.child_agent} has no record; nothing is on record for it.")
            continue
        count = sum(isinstance(item.body, ToolCall) for item in child)
        lines.append(f"Its helper {event.body.child_agent} made {_calls(count)}.")
    final = next(
        (event.body for event in reversed(work) if event.run_id == root_run_id and isinstance(event.body, Message) and event.body.final),
        None,
    )
    if isinstance(final, Message) and final.content.has() and isinstance(final.content.value, str):
        lines[-1] += f" The final message was: {final.content.value}"
    return " ".join(lines)


def _calls(count: int) -> str:
    return f"{count} tool call" if count == 1 else f"{count} tool calls"


__all__ = ["CannotShow", "main"]
