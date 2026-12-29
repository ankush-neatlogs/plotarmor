"""What the service makes of the events of a run: its passport, the referee's result and the receipts of
its writes. All of it follows from the stored events by fixed rules, and can be computed again.

There is no worker yet that does this by itself. A passport becomes final when someone asks for the
run, or lists the runs, and the run is over.
"""

from __future__ import annotations

import base64
import logging
import time
from collections.abc import Sequence

from plotarmor import passport
from plotarmor.contract import ContractError, RunResult
from plotarmor.engine import check_run
from plotarmor.interfaces import Conflict, check_scope
from plotarmor.runtime import read_earlier, to_run
from plotarmor.schema import ActionReceipt, Delegation, Event, Passport, Record, RunEnded, ShieldDecision, sha256_of
from plotarmor.service import observe
from plotarmor.storage import Database, PostgresEventStore, PostgresRecordStore

logger = logging.getLogger("plotarmor.service")

OPEN_PAGE_SIZE = 20


def opened(records: PostgresRecordStore, batch: Sequence[Event]) -> None:
    """A run that starts gets its open passport, so that it is listed while it runs."""
    for event in batch:
        if event.seq == 1:
            try:
                records.put(event.org_id, event.project_id, passport.open_passport(event))
            except Conflict:
                pass  # a retry of the first batch after the passport became final


def settle(
    database: Database,
    events: PostgresEventStore,
    records: PostgresRecordStore,
    org_id: str,
    project_id: str,
    run_id: str,
) -> Passport | None:
    """The passport of a run, made final if the run is over. None if no such run has started here."""
    stored = records.get(org_id, project_id, Passport, run_id)
    if stored is not None and stored.final:
        return stored

    with events.snapshot(org_id, project_id) as snapshot:
        work = tuple(passport.read_work(snapshot, org_id, project_id, run_id))
        if not work or work[0].seq != 1:
            return None
        due = _is_due(snapshot, work, org_id, project_id, _now_ms(database))
        branch = _branch(work, run_id) if due else ()
        earlier = tuple(read_earlier(snapshot, branch))

    evidence: list[Record | RunResult] = []
    if due:
        with observe.span("judge run"):
            result, actions = judge(branch, earlier, run_id)
        found = passport.finalize(work, run_id, result=result, receipts=passport.Receipts(actions))
        if result is not None:
            evidence.append(result)
        evidence.extend(actions or ())
    elif stored is not None:
        return stored
    else:
        found = passport.open_passport(work[0])
    try:
        records.put_all(org_id, project_id, [found, *evidence])
    except Conflict:
        # A concurrent final passport wins. A conflict with its evidence must not disappear.
        winner = records.get(org_id, project_id, Passport, run_id)
        if winner is None or not winner.final or winner == found:
            raise
        return winner
    if found.final:
        verdict = "not_judged" if found.verdict is None else str(found.verdict).lower()
        observe.count("plotarmor.runs.closed", verdict=verdict)
        ended = next(
            (event.body for event in work if event.run_id == run_id and isinstance(event.body, RunEnded)), None
        )
        if ended is not None:
            observe.count("plotarmor.runs.outcomes", outcome=ended.outcome.value)
        observe.count(
            "plotarmor.runs.costs",
            state="known" if result and result.economics.total_microusd is not None else "unknown",
        )
        for event in work:
            if isinstance(event.body, ShieldDecision):
                observe.count("plotarmor.shield.decisions", decision=event.body.decision.value)
        for finding in result.findings if result is not None else ():
            if finding.check.startswith("receipts."):
                observe.count("plotarmor.receipts.checked", status=finding.status.value)
            elif finding.check.startswith("drift."):
                observe.count("plotarmor.drift.results", result=finding.status.value)
    return found


def _branch(work: Sequence[Event], run_id: str) -> Sequence[Event]:
    """The referee judges the requested run and its descendants, not its parents or siblings."""
    selected = {run_id}
    for event in work:
        if event.run_id in selected and isinstance(event.body, Delegation):
            selected.add(event.body.child_run_id)
    return tuple(event for event in work if event.run_id in selected)


def _is_due(snapshot: object, work: Sequence[Event], org_id: str, project_id: str, now_ms: int) -> bool:
    """Close a run only after its explicit ingest boundary, or by the legacy quiet-period rule."""
    started = {event.run_id for event in work}
    ended = {event.run_id for event in work if isinstance(event.body, RunEnded)}
    named = {event.body.child_run_id for event in work if isinstance(event.body, Delegation)}
    run_ids = started | named
    state = getattr(snapshot, "ingest_state", None)
    states = state(org_id, project_id, tuple(sorted(run_ids))) if state else {}
    if any(states.get(run_id) is False for run_id in run_ids) and ended:
        return False
    if states and all(states.get(run_id) is True for run_id in run_ids):
        return passport.is_due(work, now_ms)
    received = getattr(snapshot, "latest_received_ms", None)
    latest = received(org_id, project_id, tuple(sorted(run_ids))) if received else None
    if latest is not None and not run_ids <= ended and now_ms - latest < passport.CLOSE_AFTER_MS:
        return False
    return passport.is_due(work, now_ms)


def settle_open(
    database: Database,
    events: PostgresEventStore,
    records: PostgresRecordStore,
    org_id: str,
    project_id: str,
    cursor: str | None = None,
) -> None:
    """Walk open passports before the list cursor. Closing a passport never moves its position."""
    while True:
        page = records.list(org_id, project_id, Passport, where={"final": "false"}, cursor=cursor, limit=OPEN_PAGE_SIZE)
        for found in page.records:
            try:
                settle(database, events, records, org_id, project_id, found.run_id)
            except ContractError as exc:
                # One run with a record that cannot be read must not hide the list of all the others.
                logger.warning(
                    "the passport of a run cannot be made final: %s", exc.path, extra=observe.named(found.run_id)
                )
        cursor = page.next_cursor
        if cursor is None:
            return


def result_of(
    records: PostgresRecordStore, org_id: str, project_id: str, run_id: str, found: Passport
) -> RunResult | None:
    """Only the result that the passport names. Later events cannot replace missing evidence."""
    if found.result_sha256 is None:
        return None
    check_scope(org_id, project_id, found)
    if found.run_id != run_id:
        raise ContractError("run_id", "does not match the passport")
    stored = records.get(org_id, project_id, RunResult, run_id)
    if stored is None or sha256_of(stored.to_dict()) != found.result_sha256:
        return None
    return stored


def judge(
    work: Sequence[Event], earlier: Sequence[Event], run_id: str
) -> tuple[RunResult | None, tuple[ActionReceipt, ...] | None]:
    """The referee's result and write receipts from one snapshot. Missing evidence is never a pass.

    The owner's prices and claim types are not stored in the service yet, so the checks that need them
    are `not_assessed`.
    """
    result = actions = None
    try:
        result = check_run(to_run(work, earlier=earlier))
    except (ContractError, LookupError) as exc:
        logger.warning("a run cannot be judged: %s", getattr(exc, "path", type(exc).__name__), extra=observe.named(run_id))
    try:
        actions = passport.action_receipts(event for event in work if event.run_id == run_id)
    except ContractError as exc:
        logger.warning("the writes of a run cannot be listed: %s", exc.path, extra=observe.named(run_id))
    return result, actions


def cursor_of(seq: int) -> str:
    return base64.urlsafe_b64encode(f"after-{seq}".encode()).decode().rstrip("=")


def seq_of(cursor: str | None) -> int:
    if cursor is None:
        return 0
    try:
        kind, _, number = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode().partition("-")
        if kind != "after" or not number.isascii() or not number.isdigit():
            raise ValueError(cursor)
        return int(number)
    except ValueError as exc:
        raise ContractError("cursor", "is not valid. Start again from the first page") from exc


def _now_ms(database: Database) -> int:
    """The time of day, which the times of the events are compared with. The agents set them by their
    own clocks, so this cannot be exact, and nothing here needs it to be."""
    return int(time.time() * 1000)
