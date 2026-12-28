"""Opens and closes passports over the two stores."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence

from plotarmor.contract import RunResult
from plotarmor.interfaces import Conflict, EventStore, RecordStore
from plotarmor.passport.finalize import Receipts, finalize, open_passport
from plotarmor.schema import Delegation, Event, Passport, RunEnded, RunStarted

CLOSE_AFTER_MS = 24 * 60 * 60 * 1000  # a run without an end is closed after this long without events
QUIET_MS = 60 * 1000  # effects and usage may be recorded shortly after the end

Conclude = Callable[[Sequence[Event]], tuple[RunResult | None, Receipts]]


def read_work(events: EventStore, org_id: str, project_id: str, run_id: str) -> list[Event]:
    """All events of the work that a run belongs to: from its first run down to every sub-agent. Empty
    if the run has no events."""
    mine = list(_read_run(events, org_id, project_id, run_id))
    out, waiting, seen = list(mine), [run_id], {run_id}
    if mine and isinstance(mine[0].body, RunStarted) and mine[0].body.context.root_run_id:
        waiting.append(mine[0].body.context.root_run_id)
    while waiting:
        name = waiting.pop(0)
        if name not in seen:
            seen.add(name)
            mine = list(_read_run(events, org_id, project_id, name))
            out += mine
        waiting += [
            event.body.child_run_id
            for event in mine
            if isinstance(event.body, Delegation) and event.body.child_run_id not in seen
        ]
    return out


def is_due(work: Iterable[Event], now_ms: int, quiet_ms: int = QUIET_MS) -> bool:
    """Whether the passports of this work can become final: every run has ended and it has been quiet
    since, or nothing at all has happened for a day."""
    work = list(work)
    if not work:
        return False
    times = [event.at_ms for event in work if event.at_ms is not None]
    if not times:
        return True  # an imported record without times. It was whole when it came
    quiet = now_ms - max(times)
    if quiet >= CLOSE_AFTER_MS:
        return True
    ended = {event.run_id for event in work if isinstance(event.body, RunEnded)}
    started = {event.run_id for event in work}
    named = {event.body.child_run_id for event in work if isinstance(event.body, Delegation)}
    return started | named <= ended and quiet >= quiet_ms


def settle(
    events: EventStore,
    records: RecordStore,
    org_id: str,
    project_id: str,
    run_id: str,
    now_ms: int,
    conclude: Conclude,
    *,
    quiet_ms: int = QUIET_MS,
) -> Passport | None:
    """Open the passport of a run, or make it final when it is due. Call it as often as you like.

    `conclude` gets the events of the work and returns the referee's result and the receipts. It is
    called only when the passport becomes final. A final passport stays as it is, also when more events
    arrive: `differences` finds those. None if there is no start of such a run.
    """
    stored = records.get(org_id, project_id, Passport, run_id)
    if stored is not None and stored.final:
        return stored
    work = read_work(events, org_id, project_id, run_id)
    started = next((event for event in work if event.run_id == run_id and event.seq == 1), None)
    if started is None:
        return None
    if not is_due(work, now_ms, quiet_ms):
        if stored is None:
            stored = _put(records, open_passport(started))
        return stored
    result, receipts = conclude(work)
    return _put(records, finalize(work, run_id, result=result, receipts=receipts))


def _put(records: RecordStore, passport: Passport) -> Passport:
    """If another worker made it final in the meantime, that one stands."""
    scope = (passport.org_id, passport.project_id)
    try:
        records.put(*scope, passport)
    except Conflict:
        stored = records.get(*scope, Passport, passport.run_id)
        assert stored is not None
        return stored
    return passport


def _read_run(events: EventStore, org_id: str, project_id: str, run_id: str) -> Iterator[Event]:
    seq = 0
    while page := events.read(org_id, project_id, run_id, seq):
        yield from page
        seq = page[-1].seq
