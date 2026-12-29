"""The ActionStore in Postgres, for agents on many machines.

Every method is one transaction. It first takes a lock for the thing that is acted on, the
`target_key`, so all calls about one order run one after the other, whichever process or machine they
come from. Then it reads the clock of the database server, which is the clock of this store, and decides
with the same functions as every other store: `plotarmor.shield.rules`.

A method that returns has committed, and the server has flushed the commit to its disk.

`retry` and `finish` get a record from the caller. It says which slot and which attempt is meant, and
nothing else of it is used: what is saved is made from the stored record.

A job id can be in slots with other targets. A call that stores one first takes a lock for the id, and then
the locks of all these targets in one order, so two calls never wait for each other.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

import plotarmor.shield.rules as rules
from plotarmor.canonical import canonical_json
from plotarmor.contract import ContractError
from plotarmor.schema import (
    AcceptedJob,
    ActionRecord,
    ActionState,
    Attempt,
    Claim,
    ClaimOutcome,
    ConfirmedBy,
    ExternalAction,
    Payload,
    Settlement,
    UncertainReason,
)
from plotarmor.storage.database import Cursor, Database, StorageError


class _Target:
    """All slots on one thing, read under its lock. `now` is the time of the store."""

    def __init__(self, cursor: Cursor, org_id: str, project_id: str, target_key: str) -> None:
        self._cursor, self._scope, self._key = cursor, (org_id, project_id), target_key
        _lock(cursor, (org_id, project_id, target_key))
        # Read after the lock: whoever had it before has stored times that are not later than this one.
        self.now = _clock(cursor)
        cursor.execute(
            "SELECT action_key, slot, record FROM plotarmor.action_slots "
            "WHERE org_id = %s AND project_id = %s AND target_key = %s ORDER BY action_key, slot",
            (org_id, project_id, target_key),
        )
        self.slots = tuple(_record(self._scope, *row) for row in cursor.fetchall())

    def of(self, action_key: str) -> tuple[ActionRecord, ...]:
        """The slots of one action, in order."""
        slots = tuple(record for record in self.slots if record.action_key == action_key)
        if [record.slot for record in slots] != list(range(1, len(slots) + 1)):
            raise _damaged("a slot of an action is missing")
        return slots

    def stored(self, record: ActionRecord) -> ActionRecord | None:
        return next((other for other in self.slots if _place(other) == _place(record)), None)

    def others(self, record: ActionRecord) -> tuple[ActionRecord, ...]:
        return tuple(other for other in self.slots if _place(other) != _place(record))

    def rivals(self, record: ActionRecord) -> tuple[ActionRecord, ...]:
        """`Claim.others`: also the slots elsewhere that can have moved the total of this one. A claim that
        is not committed yet cannot have: its write comes after it, and the total was read before now."""
        found = {_place(other): other for other in self.others(record)}
        total = record.attempt.total
        if total is not None and total.key:
            self._cursor.execute(
                "SELECT action_key, slot, record FROM plotarmor.action_slots "
                "WHERE org_id = %s AND project_id = %s AND settles_at_ms >= %s "
                "AND (total_key IN (%s, '') OR (total_key IS NULL AND tool = %s))",
                (*self._scope, total.at_ms - total.settle_ms, total.key, record.tool),
            )
            for row in self._cursor.fetchall():
                other = _record(self._scope, *row)
                found[_place(other)] = other
            found.pop(_place(record), None)
        return tuple(found[place] for place in sorted(found))

    def with_job(self, record: ActionRecord, job: AcceptedJob) -> ActionRecord:
        """`record` with its job. If other slots of the tool have the same id, all are marked: a status
        then says nothing about any of them. The caller of the store has no say in the mark."""
        shared = False
        for row in _same_job(self._cursor, record, job.job_id):
            other = _record(self._scope, *row)
            shared = True
            if other.job is not None and not other.job.shared:
                self.save(replace(other, job=replace(other.job, shared=True)))
        return replace(record, job=replace(job, shared=shared))

    def save(self, record: ActionRecord) -> None:
        """A slot keeps its target for good, so the one given here counts for a new slot only."""
        total = record.attempt.total
        self._cursor.execute(
            "INSERT INTO plotarmor.action_slots (org_id, project_id, action_key, slot, target_key, effect_id, "
            "state, record, tool, job_id, total_key, settles_at_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (org_id, project_id, action_key, slot) DO UPDATE SET effect_id = excluded.effect_id, "
            "state = excluded.state, record = excluded.record, tool = excluded.tool, job_id = excluded.job_id, "
            "total_key = excluded.total_key, settles_at_ms = excluded.settles_at_ms, "
            "changed_at = clock_timestamp()",
            (
                *_place(record), self._key, record.effect_id, record.state.value,
                canonical_json(record.to_dict()), record.tool, record.job.job_id if record.job else None,
                total.key if total else None, record.attempt.settles_at_ms,
            ),
        )  # fmt: skip


class PostgresActionStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def now_ms(self) -> int:
        with self._database.anyone() as cursor:
            return _clock(cursor)

    def claim(self, action: ExternalAction, attempt: Attempt, now_ms: int) -> Claim:
        with self._target(action.org_id, action.project_id, action.target_key) as target:
            now = target.now
            claim = rules.decide(action, rules.on_store_clock(attempt, now_ms, now), target.of(action.key), now)
            if claim.outcome is ClaimOutcome.RUN:
                target.save(claim.record)
            else:
                claim = replace(claim, others=target.rivals(claim.record))
            return claim

    def retry(self, record: ActionRecord, attempt: Attempt, now_ms: int) -> ActionRecord | None:
        rules.check_open(record)
        with self._target_of(record) as target:
            stored = target.stored(record)
            if stored is None or rules.has_moved_on(stored, record):
                return None
            _check_doubt(stored, None)
            again = rules.tried_again(stored, rules.on_store_clock(attempt, now_ms, target.now))
            target.save(again)
            return again

    def finish(
        self,
        record: ActionRecord,
        state: ActionState,
        now_ms: int,
        *,
        settles_at_ms: int | None = None,
        effect_id: str | None = None,
        extra_effect_ids: tuple[str, ...] = (),
        result: Payload | None = None,
        confirmed_by: ConfirmedBy | None = None,
        settlement: Settlement | None = None,
        job: AcceptedJob | None = None,
        uncertain_reason: UncertainReason | None = None,
    ) -> bool:
        rules.check_open(record)
        _check_person(
            state, confirmed_by, settlement,
            settles_at_ms=settles_at_ms, extra_effect_ids=extra_effect_ids or None, result=result,
            job=job, uncertain_reason=uncertain_reason,
        )  # fmt: skip
        with self._target_of(record, job) as target:
            stored = target.stored(record)
            if stored is None or rules.has_moved_on(stored, _with_answer_of(stored, record)):
                return False
            if state is ActionState.FAILED:
                _check_doubt(stored, settlement)
            if state is ActionState.UNCERTAIN and uncertain_reason is None:
                uncertain_reason = stored.uncertain_reason  # only the end of the doubt ends its reason
            now = target.now
            settles = stored.attempt.settles_at_ms
            if settles_at_ms is not None:
                settles = max(settles, rules.moved(settles_at_ms, now_ms, now))
            ended = replace(
                stored,
                state=state,
                attempt=replace(stored.attempt, settles_at_ms=settles),
                effect_id=effect_id,
                extra_effect_ids=extra_effect_ids,
                result=result,
                confirmed_by=confirmed_by,
                finished_at_ms=now,
                job=job or stored.job,
                uncertain_reason=uncertain_reason,
            )
            if settlement is not None:
                ended = rules.add_settlement(ended, settlement, now)
            if job is not None:
                ended = target.with_job(ended, job)
            holders = [other for other in target.others(stored) if other.effect_id == effect_id]
            slots = rules.give_effect(ended, holders)
            for slot in slots:
                target.save(slot)
            return bool(slots)

    def find(self, org_id: str, project_id: str, action_key: str) -> Sequence[ActionRecord]:
        with self._database.project(org_id, project_id) as cursor:
            cursor.execute(
                "SELECT action_key, slot, record FROM plotarmor.action_slots "
                "WHERE org_id = %s AND project_id = %s AND action_key = %s ORDER BY slot",
                (org_id, project_id, action_key),
            )
            return tuple(_record((org_id, project_id), *row) for row in cursor.fetchall())

    @contextmanager
    def _target(self, org_id: str, project_id: str, target_key: str) -> Iterator[_Target]:
        with self._database.project(org_id, project_id) as cursor:
            yield _Target(cursor, org_id, project_id, target_key)

    @contextmanager
    def _target_of(self, record: ActionRecord, job: AcceptedJob | None = None) -> Iterator[_Target]:
        """The target of a stored slot, which a slot keeps for good. If the slot is not stored, a target
        without slots. With `job`, the other slots with its id are locked too."""
        with self._database.project(record.org_id, record.project_id) as cursor:
            cursor.execute(
                "SELECT target_key FROM plotarmor.action_slots "
                "WHERE org_id = %s AND project_id = %s AND action_key = %s AND slot = %s",
                _place(record),
            )
            row = cursor.fetchone()
            key = "" if row is None else str(row[0])
            if job is not None:
                scope = (record.org_id, record.project_id)
                _lock(cursor, (*scope, "job", record.tool, job.job_id))
                cursor.execute(
                    "SELECT DISTINCT target_key FROM plotarmor.action_slots "
                    "WHERE org_id = %s AND project_id = %s AND tool = %s AND job_id = %s",
                    (*scope, record.tool, job.job_id),
                )
                _lock(cursor, *((*scope, target) for target in {key, *(str(found[0]) for found in cursor.fetchall())}))
            yield _Target(cursor, record.org_id, record.project_id, key)


def _check_person(
    state: ActionState, confirmed_by: ConfirmedBy | None, settlement: Settlement | None, **by_tool: object
) -> None:
    """A person's word is stored whole or not at all: who said it, and the state that follows from it. What
    only the tool can know, in `by_tool`, is refused: an agent would take it for the answer of the tool."""
    if settlement is None:
        if confirmed_by is ConfirmedBy.PERSON:
            raise ContractError("settlement", "must say which person confirmed the write")
        return
    for name, value in by_tool.items():
        if value is not None:
            raise ContractError(name, "is not for a person to say. Only the tool can")
    if confirmed_by not in (None, ConfirmedBy.PERSON):
        raise ContractError("confirmed_by", "must be person if there is a settlement")
    says = (ActionState.DONE, ConfirmedBy.PERSON) if settlement.happened else (ActionState.FAILED, None)
    if (state, confirmed_by) != says:
        raise ContractError("settlement", "does not fit `state` and `confirmed_by`")


def _check_doubt(stored: ActionRecord, settlement: Settlement | None) -> None:
    """The tool said that it wrote, and named another thing than it was asked for. So a lookup that finds
    nothing under the right name proves nothing, and only a person may say that it did not happen."""
    if stored.uncertain_reason is not None and settlement is None:
        raise ValueError("The answer to this write named another identity. Only a person can say that it failed.")


def _with_answer_of(stored: ActionRecord, record: ActionRecord) -> ActionRecord:
    """A person does not get the answer of a job, and so cannot send it back. It says nothing about which
    attempt is meant."""
    if stored.job is None or record.job is None:
        return record
    return replace(record, job=replace(record.job, answer=stored.job.answer))


def _record(scope: tuple[str, str], action_key: str, slot: int, text: str) -> ActionRecord:
    try:
        record = ActionRecord.from_dict(json.loads(text))
    except (ValueError, ContractError) as exc:
        raise _damaged("a record cannot be read") from exc
    if _place(record) != (*scope, action_key, slot):
        raise _damaged("a record is in the wrong place")
    return record


def _place(record: ActionRecord) -> tuple[str, str, str, int]:
    return record.org_id, record.project_id, record.action_key, record.slot


def _lock(cursor: Cursor, *names: tuple[str, ...]) -> None:
    """Hold these until the transaction ends. Always in the same order, so two calls cannot each wait for a
    lock of the other. Two names with the same number only wait for each other."""
    for number in sorted({_lock_number(name) for name in names}):
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (number,))


def _lock_number(name: Iterable[str]) -> int:
    digest = hashlib.sha256(canonical_json([*name]).encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _clock(cursor: Cursor) -> int:
    cursor.execute("SELECT floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint")
    return int(_one(cursor)[0])


def _same_job(cursor: Cursor, record: ActionRecord, job_id: str) -> list[tuple[Any, ...]]:
    """The other slots of this tool in this project with this job id."""
    cursor.execute(
        "SELECT action_key, slot, record FROM plotarmor.action_slots "
        "WHERE org_id = %s AND project_id = %s AND tool = %s AND job_id = %s "
        "AND NOT (action_key = %s AND slot = %s) ORDER BY action_key, slot",
        (record.org_id, record.project_id, record.tool, job_id, record.action_key, record.slot),
    )
    return cursor.fetchall()


def _one(cursor: Cursor) -> tuple[Any, ...]:
    row = cursor.fetchone()
    assert row is not None
    return row


def _damaged(what: str) -> StorageError:
    return StorageError(
        f"the action store is damaged: {what}. Stop the agents and restore the database. Without it nobody "
        "knows which writes were made"
    )
