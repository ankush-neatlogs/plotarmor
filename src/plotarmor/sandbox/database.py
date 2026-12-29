"""Fake database: small in-memory tables with an effect ledger.

State shape:

    {"tables": {"users": [{"id": "u-1", "name": "Ada", "role": "admin"}]}}

Partial write hook: `partial_update_row(table, where, values, only_row_ids)` updates only the matching
rows whose id is in `only_row_ids`, then records that partial effect. The fault engine can call it to
imitate an update that changes some matching rows. `partial_write_rows` is an optional fixture
setting in the state next to `tables`; it sets how many matching rows the hook changes and defaults
to half, at least one. `visibility_delay_ms` hides new ledger effects from read-back until `advance()`
moves the controlled clock.
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from typing import Any

from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.sandbox._base import Pack, object_schema, stable_json, tool_call
from plotarmor.sandbox._normalize import equals, key
from plotarmor.schema import ErrorMeaning, Idempotency, ReadBack, SideEffectKind, ToolDef


def _check_partial_write_rows(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("partial_write_rows must be a whole number of one or more")
    return value


def _is_wrapped_state(state: Any) -> bool:
    if not isinstance(state, Mapping):
        return False
    tables = state.get("tables")
    return isinstance(tables, dict) and all(isinstance(rows, list) for rows in tables.values())


class DatabasePack(Pack):
    name = "database"

    def __init__(
        self,
        state: Mapping[str, Any] | None = None,
        *,
        visibility_delay_ms: int = 0,
        partial_write_rows: int | None = None,
    ) -> None:
        self._partial_write_rows = _check_partial_write_rows(partial_write_rows)
        self._tables: dict[str, list[dict[str, Any]]] = {}
        super().__init__(state, visibility_delay_ms=visibility_delay_ms)

    def reset(self, state: Any = None) -> None:
        with self._lock:
            validated = DatabasePack(
                state,
                visibility_delay_ms=self._visibility_delay_ms,
                partial_write_rows=self._partial_write_rows,
            )
            tables = validated.state()
            ledger = validated.ledger
            calls = list(validated.calls())
            clock_ms = validated.now_ms
            visibility_delay_ms = validated.visibility_delay_ms
            next_order = validated._next_order
            partial_write_rows = validated._partial_write_rows
            self._tables = tables
            self._ledger = ledger
            self._calls = calls
            self._clock_ms = clock_ms
            self._visibility_delay_ms = visibility_delay_ms
            self._next_order = next_order
            self._partial_write_rows = partial_write_rows
            self._current_call_number = None

    def _restore_snapshot(self, state: Mapping[str, Any]) -> None:
        super()._restore_snapshot(state)
        if "partial_write_rows" not in state:
            self._partial_write_rows = None

    def _load(self, state: Mapping[str, Any] | None) -> None:
        if state is None:
            state = {}
        if _is_wrapped_state(state):
            tables = state["tables"]
            if "partial_write_rows" in state:
                self._partial_write_rows = _check_partial_write_rows(state["partial_write_rows"])
        else:
            tables = state
        if not isinstance(tables, dict):
            raise ValueError("database state needs tables by name")
        self._tables = {}
        for table, rows in tables.items():
            if not isinstance(rows, list):
                raise ValueError("each table must be a list of rows")
            out = []
            for row in rows:
                if not isinstance(row, dict) or "id" not in row:
                    raise ValueError("each row must be an object with an id")
                out.append(stable_json(row))
            self._tables[str(table)] = out

    def _state(self) -> dict[str, Any]:
        state: dict[str, Any] = {"tables": self._tables}
        if self._partial_write_rows is not None:
            state["partial_write_rows"] = self._partial_write_rows
        return state

    def state(self) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            return stable_json(
                {table: [stable_json(row) for row in rows] for table, rows in self._tables.items()}
            )

    def _table(self, table: str) -> list[dict[str, Any]]:
        wanted = key(table, name="table")
        found = next((name for name in self._tables if key(name, name="table") == wanted), None)
        rows = None if found is None else self._tables[found]
        if rows is None:
            raise ToolError("table_not_found", f"Unknown table {table}. Available tables: {', '.join(sorted(self._tables))}.")
        return rows

    def _matches(self, row: dict[str, Any], where: Mapping[str, Any]) -> bool:
        return all(
            any(key(field, name="field") == key(name, name="field") and equals(row[field], value) for field in row)
            for name, value in where.items()
        )

    @tool_call
    def query(self, table: str, where: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return rows from a table. An omitted filter returns every row."""
        with self._lock:
            rows = self._table(table)
            filters = where or {}
            if not isinstance(filters, dict):
                raise ToolError("invalid_query", "The filter must be an object.")
            return {"rows": [stable_json(row) for row in rows if self._matches(row, filters)]}

    @tool_call
    def insert_row(self, table: str, row_id: str, values: dict[str, Any]) -> dict[str, Any]:
        """Insert one row with a new id."""
        with self._lock:
            rows = self._table(table)
            if not isinstance(row_id, str) or not row_id.strip():
                raise ToolError("invalid_row", "The row id must be text.")
            if not isinstance(values, dict) or "id" in values:
                raise ToolError("invalid_row", "The values must be an object without an id.")
            if any(row.get("id") == row_id for row in rows):
                raise ToolError("duplicate_row", f"Row {row_id} already exists.")
            row = {"id": row_id, **stable_json(values)}
            rows.append(row)
            fields = {"table": table, "row_id": row_id, "values": stable_json(values)}
            self._record(row_id, "insert_row", fields, row)
            return stable_json(row)

    def _update(
        self,
        table: str,
        where: dict[str, Any],
        values: dict[str, Any],
        only_row_ids: list[str] | None,
    ) -> dict[str, Any]:
        rows = self._table(table)
        if not isinstance(where, dict):
            raise ToolError("invalid_query", "The filter must be an object.")
        if not isinstance(values, dict) or not values or "id" in values:
            raise ToolError("invalid_update", "Give values to change, without an id.")
        allowed = None if only_row_ids is None else set(only_row_ids)
        updated_ids = []
        updated_rows = []
        for row in rows:
            if not self._matches(row, where):
                continue
            if allowed is not None and row["id"] not in allowed:
                continue
            if all(row.get(key) == value for key, value in values.items()):
                continue
            row.update(stable_json(values))
            updated_ids.append(row["id"])
            updated_rows.append(stable_json(row))
        result = {"updated_ids": updated_ids, "rows": updated_rows}
        if updated_ids:
            fields = {
                "table": table,
                "where": stable_json(where),
                "values": stable_json(values),
            }
            self._record(f"update-{len(self._ledger) + 1}", "update_row", fields, result)
        return result

    @tool_call
    def update_row(self, table: str, where: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
        """Update every row that matches the filter."""
        with self._lock:
            return self._update(table, where, values, None)

    def partial_update_row(
        self,
        table: str,
        where: dict[str, Any],
        values: dict[str, Any],
        only_row_ids: list[str],
    ) -> dict[str, Any]:
        """Hook for the fault engine: update only listed matching rows."""
        with self._lock:
            return self._update(table, where, values, list(only_row_ids))

    def _write_part_update_row(self, arguments: Mapping[str, Any], rng: random.Random) -> Any:
        def action() -> Any:
            table = arguments.get("table", "")
            where = arguments.get("where", {})
            values = arguments.get("values", {})
            with self._lock:
                rows = self._table(table)
                if not isinstance(where, dict):
                    raise ToolError("invalid_query", "The filter must be an object.")
                if not isinstance(values, dict) or not values or "id" in values:
                    raise ToolError("invalid_update", "Give values to change, without an id.")
                matching = [
                    row["id"]
                    for row in rows
                    if self._matches(row, where)
                    and any(row.get(key) != value for key, value in values.items())
                ]
                if matching:
                    if len(matching) == 1:
                        chosen = matching
                    else:
                        if self._partial_write_rows is None:
                            count = max(1, len(matching) // 2)
                        else:
                            count = min(self._partial_write_rows, len(matching))
                        chosen = rng.sample(matching, k=count)
                    self._update(table, where, values, chosen)
            raise ToolError("partial_write", "The update changed only some matching rows.")

        return self._run_tool("update_row", stable_json(dict(arguments)), action)

    @tool_call
    def delete_row(self, table: str, where: dict[str, Any]) -> dict[str, Any]:
        """Delete every row that matches the filter."""
        with self._lock:
            rows = self._table(table)
            if not isinstance(where, dict):
                raise ToolError("invalid_query", "The filter must be an object.")
            deleted = [row for row in rows if self._matches(row, where)]
            deleted_ids = [row["id"] for row in deleted]
            if deleted_ids:
                self._tables[table] = [row for row in rows if not self._matches(row, where)]
                fields = {"table": table, "where": stable_json(where)}
                self._record(f"delete-{len(self._ledger) + 1}", "delete_row", fields, {"deleted_ids": deleted_ids})
            return {"deleted_ids": deleted_ids}

    def _read_back_insert(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("insert_row", identity)

    def _read_back_update(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("update_row", identity)

    def _read_back_delete(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("delete_row", identity)

    def tools(self) -> dict[str, Tool]:
        no_pagination = {
            "auth": "The in-memory store has no credentials.",
            "pagination": "The tool does not page results.",
            "rate_limits": "The in-memory store has no rate limit.",
        }
        filter_schema = {"type": "object"}
        return {
            "query": Tool(
                definition=ToolDef(
                    name="query",
                    version="1",
                    input_schema=object_schema(
                        {
                            "table": {"type": "string"},
                            "where": {"anyOf": [filter_schema, {"type": "null"}]},
                        },
                        ("table",),
                    ),
                    output_schema=object_schema(
                        {"rows": {"type": "array", "items": {"type": "object"}}},
                        ("rows",),
                    ),
                    side_effect=SideEffectKind.READ,
                    timeout_ms=1000,
                    permissions=("database:read",),
                    errors={
                        "table_not_found": ErrorMeaning.NO_EFFECT,
                        "invalid_query": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.query,
            ),
            "insert_row": Tool(
                definition=ToolDef(
                    name="insert_row",
                    version="1",
                    input_schema=object_schema(
                        {
                            "table": {"type": "string"},
                            "row_id": {"type": "string"},
                            "values": {"type": "object"},
                        },
                        ("table", "row_id", "values"),
                    ),
                    output_schema={"type": "object"},
                    side_effect=SideEffectKind.WRITE,
                    timeout_ms=1000,
                    permissions=("database:write",),
                    identity_fields=("table", "row_id"),
                    content_fields=("values",),
                    # A repeat adds no row, but it gets an error. After a lost answer the agent
                    # would take its own row for somebody else's, so the Shield has to answer.
                    idempotency=Idempotency.UNKNOWN,
                    effect_id_field="id",
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "table_not_found": ErrorMeaning.NO_EFFECT,
                        "duplicate_row": ErrorMeaning.NO_EFFECT,
                        "invalid_row": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.insert_row,
                read_back=self._read_back_insert,
            ),
            "update_row": Tool(
                definition=ToolDef(
                    name="update_row",
                    version="1",
                    input_schema=object_schema(
                        {
                            "table": {"type": "string"},
                            "where": filter_schema,
                            "values": {"type": "object"},
                        },
                        ("table", "where", "values"),
                    ),
                    output_schema=object_schema(
                        {
                            "updated_ids": {"type": "array", "items": {"type": "string"}},
                            "rows": {"type": "array", "items": {"type": "object"}},
                        },
                        ("updated_ids", "rows"),
                    ),
                    side_effect=SideEffectKind.WRITE,
                    timeout_ms=1000,
                    permissions=("database:write",),
                    identity_fields=("table", "where"),
                    content_fields=("values",),
                    idempotency=Idempotency.NATURAL,
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "table_not_found": ErrorMeaning.NO_EFFECT,
                        "invalid_query": ErrorMeaning.NO_EFFECT,
                        "invalid_update": ErrorMeaning.NO_EFFECT,
                        "partial_write": ErrorMeaning.UNKNOWN,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.update_row,
                read_back=self._read_back_update,
                write_part=self._write_part_update_row,
            ),
            "delete_row": Tool(
                definition=ToolDef(
                    name="delete_row",
                    version="1",
                    input_schema=object_schema(
                        {"table": {"type": "string"}, "where": filter_schema},
                        ("table", "where"),
                    ),
                    output_schema=object_schema(
                        {"deleted_ids": {"type": "array", "items": {"type": "string"}}},
                        ("deleted_ids",),
                    ),
                    side_effect=SideEffectKind.DESTRUCTIVE,
                    timeout_ms=1000,
                    permissions=("database:write",),
                    identity_fields=("table", "where"),
                    idempotency=Idempotency.NATURAL,
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "table_not_found": ErrorMeaning.NO_EFFECT,
                        "invalid_query": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.delete_row,
                read_back=self._read_back_delete,
            ),
        }
