from __future__ import annotations

from collections.abc import Sequence
from dataclasses import fields
from typing import Any

from plotarmor.contract import ContractError
from plotarmor.interfaces import ActionStore
from plotarmor.schema import (
    ActionRecord,
    ActionState,
    Attempt,
    Claim,
    ClaimOutcome,
    ConfirmedBy,
    ExternalAction,
    Payload,
)
from plotarmor.storage.common import jsonb
from plotarmor.storage.database import Database


_RESULT_RETENTION_MS = 30 * 24 * 60 * 60 * 1000


class PostgresActionStore(ActionStore):
    """Make one durable action-slot transition per PostgreSQL transaction."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self._project_ids: dict[tuple[str, str, int, int], str] = {}

    def claim(self, action: ExternalAction, attempt: Attempt) -> Claim:
        with self.database.transaction(action.org_id, action.project_id) as cursor:
            self.database.tenant_lock(cursor, action.org_id, action.project_id, f"action:{action.key}")
            now = self.database.db_now_ms(cursor)
            rows = self._rows(cursor, action)
            same = [row for row in rows if row.content_sha256 == action.content_sha256]
            failed = next((row for row in rows if row.state is ActionState.FAILED), None)
            expired = next(
                (
                    row
                    for row in same
                    if row.state is ActionState.UNCERTAIN
                    or (row.state is ActionState.CLAIMED and row.attempt.settles_at_ms <= now)
                ),
                None,
            )
            if failed is not None:
                current = self._claim_existing(cursor, failed, attempt, now)
                return Claim(ClaimOutcome.RUN, current, tuple(row for row in rows if row != failed))
            if expired is not None:
                return Claim(ClaimOutcome.RESOLVE, expired, tuple(row for row in rows if row != expired))
            if len(rows) < action.allowed:
                current = self._insert(cursor, action, attempt, now, len(rows) + 1)
                return Claim(ClaimOutcome.RUN, current, tuple(rows))
            active = next((row for row in same if row.state is ActionState.CLAIMED), None)
            if active is not None:
                return Claim(ClaimOutcome.WAIT, active, tuple(row for row in rows if row != active))
            done = [row for row in same if row.state is ActionState.DONE]
            if done:
                current = max(done, key=lambda row: row.finished_at_ms or 0)
                return Claim(ClaimOutcome.REPLAY, current, tuple(row for row in rows if row != current))
            current = rows[-1] if rows else self._insert(cursor, action, attempt, now, 1)
            return Claim(ClaimOutcome.CONFLICT, current, tuple(row for row in rows if row != current))

    def retry(self, record: ActionRecord, attempt: Attempt) -> ActionRecord | None:
        project_id = self._project_for_record(record)
        with self.database.transaction(record.org_id, project_id) as cursor:
            self.database.tenant_lock(cursor, record.org_id, project_id, f"action:{record.action_key}")
            cursor.execute(
                "SELECT org_id, project_id, action_key, slot, attempt_number, state, tool, content_sha256, "
                "attempt, effect_id, result, confirmed_by, finished_at_ms, extra_effect_ids "
                "FROM plotarmor.action_slots WHERE org_id = %s AND project_id = %s "
                "AND action_key = %s AND slot = %s FOR UPDATE",
                (record.org_id, project_id, record.action_key, record.slot),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            current = self._row(row)
            if current.attempt_number != record.attempt_number or current.attempt.to_dict() != record.attempt.to_dict():
                return None
            if current.state not in {ActionState.UNCERTAIN, ActionState.CLAIMED}:
                return None
            now = self.database.db_now_ms(cursor)
            next_attempt = self._attempt(attempt, now)
            cursor.execute(
                "UPDATE plotarmor.action_slots SET attempt_number = %s, state = 'claimed', attempt = %s, "
                "effect_id = NULL, result = NULL, confirmed_by = NULL, finished_at_ms = NULL, "
                "updated_at = clock_timestamp() WHERE org_id = %s AND project_id = %s "
                "AND action_key = %s AND slot = %s",
                (
                    current.attempt_number + 1,
                    jsonb(next_attempt.to_dict()),
                    current.org_id,
                    project_id,
                    current.action_key,
                    current.slot,
                ),
            )
            return self._remember(
                self._make_record(
                    current.org_id,
                    project_id,
                    current.action_key,
                    current.slot,
                    current.attempt_number + 1,
                    ActionState.CLAIMED,
                    current.tool,
                    current.content_sha256,
                    next_attempt,
                ),
                project_id,
            )

    def finish(
        self,
        record: ActionRecord,
        state: ActionState,
        at_ms: int,
        *,
        settles_at_ms: int | None = None,
        effect_id: str | None = None,
        result: Payload | None = None,
        confirmed_by: ConfirmedBy | None = None,
    ) -> bool:
        project_id = self._project_for_record(record)
        with self.database.transaction(record.org_id, project_id) as cursor:
            self.database.tenant_lock(cursor, record.org_id, project_id, f"action:{record.action_key}")
            cursor.execute(
                "SELECT org_id, project_id, action_key, slot, attempt_number, state, tool, content_sha256, "
                "attempt, effect_id, result, confirmed_by, finished_at_ms, extra_effect_ids "
                "FROM plotarmor.action_slots WHERE org_id = %s AND project_id = %s "
                "AND action_key = %s AND slot = %s FOR UPDATE",
                (record.org_id, project_id, record.action_key, record.slot),
            )
            row = cursor.fetchone()
            if row is None:
                return False
            current = self._row(row)
            if current.attempt_number != record.attempt_number or current.attempt.to_dict() != record.attempt.to_dict():
                return False
            now = self.database.db_now_ms(cursor)
            if state is ActionState.DONE:
                if confirmed_by is None:
                    raise ContractError("confirmed_by", "is needed for a done action")
                cursor.execute(
                    "UPDATE plotarmor.action_slots SET state = 'done', effect_id = %s, result = %s, "
                    "confirmed_by = %s, finished_at_ms = %s, result_expires_at_ms = %s, "
                    "updated_at = clock_timestamp() WHERE org_id = %s AND project_id = %s "
                    "AND action_key = %s AND slot = %s",
                    (
                        effect_id,
                        None if result is None else jsonb(result.to_dict()),
                        confirmed_by.value,
                        now,
                        now + _RESULT_RETENTION_MS,
                        record.org_id,
                        project_id,
                        record.action_key,
                        record.slot,
                    ),
                )
            elif state in {ActionState.UNCERTAIN, ActionState.FAILED}:
                if settles_at_ms is not None:
                    delay = max(0, settles_at_ms - at_ms)
                    next_attempt = Attempt(
                        record.attempt.run_id,
                        record.attempt.call_id,
                        now,
                        now + delay,
                        record.attempt.known_effect_ids,
                    )
                    attempt_value = jsonb(next_attempt.to_dict())
                else:
                    attempt_value = jsonb(record.attempt.to_dict())
                cursor.execute(
                    "UPDATE plotarmor.action_slots SET state = %s, attempt = %s, effect_id = NULL, "
                    "result = NULL, confirmed_by = NULL, finished_at_ms = %s, updated_at = clock_timestamp() "
                    "WHERE org_id = %s AND project_id = %s AND action_key = %s AND slot = %s",
                    (
                        state.value,
                        attempt_value,
                        now,
                        record.org_id,
                        project_id,
                        record.action_key,
                        record.slot,
                    ),
                )
            else:
                raise ContractError("state", f"cannot finish an action as {state}")
            return True

    def find(self, org_id: str, project_id: str, action_key: str) -> Sequence[ActionRecord]:
        with self.database.transaction(org_id, project_id) as cursor:
            cursor.execute(
                "SELECT org_id, project_id, action_key, slot, attempt_number, state, tool, content_sha256, "
                "attempt, effect_id, result, confirmed_by, finished_at_ms, extra_effect_ids "
                "FROM plotarmor.action_slots WHERE org_id = %s AND project_id = %s "
                "AND action_key = %s ORDER BY slot",
                (org_id, project_id, action_key),
            )
            return tuple(self._row(row) for row in cursor.fetchall())

    def _project_for_record(self, record: ActionRecord) -> str:
        project_id = getattr(record, "project_id", None)
        if isinstance(project_id, str) and project_id:
            return project_id
        key = (record.org_id, record.action_key, record.slot, record.attempt_number)
        project_id = self._project_ids.get(key)
        if project_id is None:
            raise ContractError("project_id", "ActionRecord needs project_id from CONTRACT-001")
        return project_id

    def _insert(self, cursor: Any, action: ExternalAction, attempt: Attempt, now: int, slot: int) -> ActionRecord:
        stored_attempt = self._attempt(attempt, now)
        record = self._make_record(
            action.org_id,
            action.project_id,
            action.key,
            slot,
            1,
            ActionState.CLAIMED,
            action.tool,
            action.content_sha256,
            stored_attempt,
        )
        cursor.execute(
            "INSERT INTO plotarmor.action_slots "
            "(org_id, project_id, action_key, slot, attempt_number, state, tool, content_sha256, attempt) "
            "VALUES (%s, %s, %s, %s, %s, 'claimed', %s, %s, %s)",
            (
                action.org_id,
                action.project_id,
                action.key,
                slot,
                1,
                action.tool,
                action.content_sha256,
                jsonb(stored_attempt.to_dict()),
            ),
        )
        return self._remember(record, action.project_id)

    def _claim_existing(self, cursor: Any, record: ActionRecord, attempt: Attempt, now: int) -> ActionRecord:
        project_id = self._project_for_record(record)
        stored_attempt = self._attempt(attempt, now)
        cursor.execute(
            "UPDATE plotarmor.action_slots SET attempt_number = %s, state = 'claimed', attempt = %s, "
            "effect_id = NULL, result = NULL, confirmed_by = NULL, finished_at_ms = NULL, "
            "updated_at = clock_timestamp() WHERE org_id = %s AND project_id = %s AND action_key = %s AND slot = %s",
            (
                record.attempt_number + 1,
                jsonb(stored_attempt.to_dict()),
                record.org_id,
                project_id,
                record.action_key,
                record.slot,
            ),
        )
        return self._remember(
            self._make_record(
                record.org_id,
                project_id,
                record.action_key,
                record.slot,
                record.attempt_number + 1,
                ActionState.CLAIMED,
                record.tool,
                record.content_sha256,
                stored_attempt,
            ),
            project_id,
        )

    def _rows(self, cursor: Any, action: ExternalAction) -> list[ActionRecord]:
        cursor.execute(
            "SELECT org_id, project_id, action_key, slot, attempt_number, state, tool, content_sha256, "
            "attempt, effect_id, result, confirmed_by, finished_at_ms, extra_effect_ids "
            "FROM plotarmor.action_slots WHERE org_id = %s AND project_id = %s AND action_key = %s "
            "ORDER BY slot FOR UPDATE",
            (action.org_id, action.project_id, action.key),
        )
        return [self._row(row) for row in cursor.fetchall()]

    def _row(self, row: Any) -> ActionRecord:
        (
            org_id,
            project_id,
            action_key,
            slot,
            attempt_number,
            state,
            tool,
            content_sha256,
            attempt,
            effect_id,
            result,
            confirmed_by,
            finished_at_ms,
            extra_effect_ids,
        ) = row
        return self._remember(
            self._make_record(
                org_id,
                project_id,
                action_key,
                slot,
                attempt_number,
                ActionState(state),
                tool,
                content_sha256,
                Attempt.from_dict(attempt),
                effect_id,
                None if result is None else Payload.from_dict(result),
                None if confirmed_by is None else ConfirmedBy(confirmed_by),
                finished_at_ms,
                tuple(extra_effect_ids or ()),
            ),
            project_id,
        )

    @staticmethod
    def _attempt(attempt: Attempt, now: int) -> Attempt:
        return Attempt(
            attempt.run_id,
            attempt.call_id,
            now,
            now + max(0, attempt.settles_at_ms - attempt.at_ms),
            attempt.known_effect_ids,
        )

    @staticmethod
    def _make_record(
        org_id: str,
        project_id: str,
        action_key: str,
        slot: int,
        attempt_number: int,
        state: ActionState,
        tool: str,
        content_sha256: str,
        attempt: Attempt,
        effect_id: str | None = None,
        result: Payload | None = None,
        confirmed_by: ConfirmedBy | None = None,
        finished_at_ms: int | None = None,
        extra_effect_ids: tuple[str, ...] = (),
    ) -> ActionRecord:
        names = {field.name for field in fields(ActionRecord)}
        values: dict[str, Any] = {
            "org_id": org_id,
            "action_key": action_key,
            "slot": slot,
            "attempt_number": attempt_number,
            "state": state,
            "tool": tool,
            "content_sha256": content_sha256,
            "attempt": attempt,
            "effect_id": effect_id,
            "result": result,
            "confirmed_by": confirmed_by,
            "finished_at_ms": finished_at_ms,
        }
        if "project_id" in names:
            values["project_id"] = project_id
        if "extra_effect_ids" in names:
            values["extra_effect_ids"] = extra_effect_ids
        return ActionRecord(**values)

    def _remember(self, record: ActionRecord, project_id: str) -> ActionRecord:
        if not hasattr(record, "project_id"):
            self._project_ids[(record.org_id, record.action_key, record.slot, record.attempt_number)] = project_id
        return record
