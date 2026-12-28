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
from typing import Any

from plotarmor import passport
from plotarmor.contract import ContractError, RunResult
from plotarmor.engine import check_run
from plotarmor.interfaces import Conflict, check_scope
from plotarmor.runtime import read_earlier, read_work, to_run
from plotarmor.schema import ActionReceipt, Event, Passport, sha256_of
from plotarmor.storage import Database, PostgresEventStore, PostgresRecordStore

logger = logging.getLogger("plotarmor.service")

SETTLED_AT_ONCE = 20  # open passports that one request for the list looks at


def opened(records: PostgresRecordStore, batch: Sequence[Event]) -> None:
    """A run that starts gets its open passport, so that it is listed while it runs."""
    for event in batch:
        if event.seq == 1:
            _keep(records, passport.open_passport(event))


def settle(
    database: Database,
    events: PostgresEventStore,
    records: PostgresRecordStore,
    org_id: str,
    project_id: str,
    run_id: str,
) -> Passport | None:
    """The passport of a run, made final if the run is over. None if no such run has started here."""
    made: dict[str, Any] = {}

    def conclude(_: Sequence[Event]) -> tuple[RunResult | None, passport.Receipts]:
        made["result"], made["actions"] = judge(events, org_id, project_id, run_id)
        return made["result"], passport.Receipts(made["actions"], None)

    found = passport.settle(events, records, org_id, project_id, run_id, _now_ms(database), conclude)
    result = made.get("result")
    # Another request may have made the passport final at the same moment, from fewer events. Only what
    # the stored passport was made of is kept beside it.
    if found is not None and result is not None and found.result_sha256 == sha256_of(result.to_dict()):
        _keep(records, result)
        for receipt in made["actions"] or ():
            _keep(records, receipt)
    return found


def settle_open(
    database: Database, events: PostgresEventStore, records: PostgresRecordStore, org_id: str, project_id: str
) -> None:
    """Look at the newest open passports of the project, and make final those whose runs are over."""
    page = records.list(org_id, project_id, Passport, where={"final": "false"}, limit=SETTLED_AT_ONCE)
    for found in page.records:
        try:
            settle(database, events, records, org_id, project_id, found.run_id)
        except ContractError as exc:
            # One run with a record that cannot be read must not hide the list of all the others.
            logger.warning("the passport of a run cannot be made final: %s", exc.path)


def result_of(
    events: PostgresEventStore, records: PostgresRecordStore, org_id: str, project_id: str, run_id: str, found: Passport
) -> RunResult | None:
    """The referee's result that a final passport names, or None if it names none, or if the events no
    longer give that result."""
    if found.result_sha256 is None:
        return None
    check_scope(org_id, project_id, found)
    if found.run_id != run_id:
        raise ContractError("run_id", "does not match the passport")
    stored = records.get(org_id, project_id, RunResult, run_id)
    if stored is None:
        stored, _ = judge(events, org_id, project_id, run_id)
        if stored is not None and sha256_of(stored.to_dict()) == found.result_sha256:
            _keep(records, stored)
    if stored is None or sha256_of(stored.to_dict()) != found.result_sha256:
        return None
    return stored


def judge(
    events: PostgresEventStore, org_id: str, project_id: str, run_id: str
) -> tuple[RunResult | None, tuple[ActionReceipt, ...] | None]:
    """The referee's result for a run with its sub-agents, and the receipts of the writes of the run.
    None for what the events do not give: that is a gap, and never a pass.

    The owner's prices and claim types are not stored in the service yet, so the checks that need them
    are `not_assessed`.
    """
    work = list(read_work(events, org_id, project_id, run_id))
    result = actions = None
    try:
        result = check_run(to_run(work, earlier=read_earlier(events, work)))
    except (ContractError, LookupError) as exc:
        logger.warning("a run cannot be judged: %s", getattr(exc, "path", type(exc).__name__))
    try:
        actions = passport.action_receipts([event for event in work if event.run_id == run_id])
    except ContractError as exc:
        logger.warning("the writes of a run cannot be listed: %s", exc.path)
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


def _keep(records: PostgresRecordStore, record: Any) -> None:
    """Store a record that follows from the events. If one is there already, that one stands."""
    scope = record.scope if isinstance(record, RunResult) else getattr(record, "action", record)
    try:
        records.put(scope.org_id, scope.project_id, record)
    except Conflict:
        pass


def _now_ms(database: Database) -> int:
    """The time of day, which the times of the events are compared with. The agents set them by their
    own clocks, so this cannot be exact, and nothing here needs it to be."""
    return int(time.time() * 1000)
