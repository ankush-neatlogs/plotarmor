"""Fake calendars with an in-memory event list and ledger.

State shape:

    {
        "events": {
            "event-1": {
                "event_id": "event-1",
                "calendar_id": "work",
                "title": "Sync",
                "start": "2025-01-01T09:00:00Z",
                "end": "2025-01-01T10:00:00Z",
                "attendees": ["a@example.test"],
                "status": "active"
            }
        }
    }

Overlapping events stay in state, so a double booking is visible. `visibility_delay_ms` hides new
ledger effects from read-back until `advance()` moves the controlled clock.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.sandbox._base import Pack, object_schema, stable_json, tool_call
from plotarmor.sandbox._normalize import key, text, time_text
from plotarmor.schema import ErrorMeaning, Idempotency, ReadBack, SideEffectKind, ToolDef

EVENT_SCHEMA = object_schema(
    {
        "event_id": {"type": "string"},
        "calendar_id": {"type": "string"},
        "title": {"type": "string"},
        "start": {"type": "string"},
        "end": {"type": "string"},
        "attendees": {"type": "array", "items": {"type": "string"}},
        "status": {"type": "string"},
    },
    ("event_id", "calendar_id", "title", "start", "end", "attendees", "status"),
)


class CalendarPack(Pack):
    name = "calendar"

    def __init__(
        self,
        state: Mapping[str, Any] | None = None,
        *,
        visibility_delay_ms: int = 0,
    ) -> None:
        self._events: dict[str, dict[str, Any]] = {}
        super().__init__(state, visibility_delay_ms=visibility_delay_ms)

    def _load(self, state: Mapping[str, Any] | None) -> None:
        if state is None:
            state = {"events": {}}
        events = state.get("events", {})
        if not isinstance(events, (dict, list)):
            raise ValueError("calendar state needs a list or object of events")
        items = events.items() if isinstance(events, dict) else [
            (event.get("id", event.get("event_id")), event) for event in events
        ]
        self._events = {}
        for raw_id, event in items:
            if not isinstance(event, dict):
                raise ValueError("each event must be an object")
            event_id = str(event.get("event_id", event.get("id", raw_id)))
            record = {field: stable_json(value) for field, value in event.items() if field != "id"}
            record["calendar_id"] = text(record.get("calendar_id", ""), name="calendar_id")
            record["start"] = time_text(record["start"], name="start")
            record["end"] = time_text(record["end"], name="end")
            record["event_id"] = event_id
            self._events[event_id] = record
    def _state(self) -> dict[str, Any]:
        return {"events": self._events}

    def state(self) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            events = []
            for event_id in sorted(self._events):
                record = {key: value for key, value in self._events[event_id].items() if key != "event_id"}
                record["id"] = event_id
                events.append(record)
            return stable_json({"events": events})

    @tool_call
    def list_events(
        self,
        calendar_id: str,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        """List events for one calendar, optionally inside a time range."""
        with self._lock:
            if not isinstance(calendar_id, str) or not all(isinstance(item, (str, type(None))) for item in (start, end)):
                raise ToolError("invalid_query", "The calendar, start and end must be text.")
            calendar = key(calendar_id, name="calendar_id")
            calendars = {key(event["calendar_id"], name="calendar_id") for event in self._events.values()}
            if calendar == "primary":
                if len(calendars) != 1:
                    raise ToolError("calendar_not_found", f"Unknown calendar primary. Available calendars: {', '.join(sorted(calendars))}.")
                calendar = next(iter(calendars))
            elif calendar not in calendars:
                raise ToolError("calendar_not_found", f"Unknown calendar {calendar_id}. Available calendars: {', '.join(sorted(calendars))}.")
            start_value = time_text(start, name="start") if start is not None else None
            end_value = time_text(end, name="end") if end is not None else None
            events = []
            for event in self._events.values():
                if key(event["calendar_id"], name="calendar_id") != calendar:
                    continue
                if start_value is not None and event["start"] < start_value:
                    continue
                if end_value is not None and event["end"] > end_value:
                    continue
                events.append(stable_json(event))
            return {"events": events}

    @tool_call
    def create_event(
        self,
        calendar_id: str,
        title: str,
        start: str,
        end: str,
        attendees: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create an event on a calendar."""
        with self._lock:
            if not all(isinstance(value, str) and value.strip() for value in (calendar_id, title, start, end)):
                raise ToolError("invalid_event", "Calendar, title, start and end must be text.")
            if attendees is not None and (
                not isinstance(attendees, list)
                or any(not isinstance(address, str) or not address.strip() for address in attendees)
            ):
                raise ToolError("invalid_event", "Attendees must be a list of text addresses.")
            calendar_id = text(calendar_id, name="calendar_id")
            start = time_text(start, name="start")
            end = time_text(end, name="end")
            if end <= start:
                raise ToolError("invalid_time", "The event end must be after its start.")
            if attendees is not None and (
                not isinstance(attendees, list)
                or any(not isinstance(address, str) or not address.strip() for address in attendees)
            ):
                raise ToolError("invalid_event", "Attendees must be a list of text addresses.")
            event_id = f"event-{len(self._events) + 1}"
            event = {
                "event_id": event_id,
                "calendar_id": calendar_id,
                "title": title,
                "start": start,
                "end": end,
                "attendees": stable_json(attendees or []),
                "status": "active",
            }
            self._events[event_id] = event
            fields = {
                "calendar_id": calendar_id,
                "title": title,
                "start": start,
                "end": end,
                "attendees": stable_json(attendees or []),
            }
            self._record(event_id, "create_event", fields, event)
            return stable_json(event)

    @tool_call
    def move_event(self, event_id: str, start: str, end: str) -> dict[str, Any]:
        """Move an event to a new start and end."""
        with self._lock:
            event = self._events.get(event_id)
            if event is None:
                raise ToolError("event_not_found", f"Event {event_id} was not found.")
            if not all(isinstance(value, str) and value.strip() for value in (start, end)):
                raise ToolError("invalid_event", "Start and end must be text.")
            start = time_text(start, name="start")
            end = time_text(end, name="end")
            if end <= start:
                raise ToolError("invalid_time", "The event end must be after its start.")
            if event["start"] != start or event["end"] != end:
                event["start"] = start
                event["end"] = end
                fields = {"event_id": event_id, "start": start, "end": end}
                # The id of the event would name its creation and every move.
                self._record(f"move-{len(self._ledger) + 1}", "move_event", fields, event)
            return stable_json(event)

    @tool_call
    def cancel_event(self, event_id: str) -> dict[str, Any]:
        """Cancel one event."""
        with self._lock:
            event = self._events.get(event_id)
            if event is None:
                raise ToolError("event_not_found", f"Event {event_id} was not found.")
            if event["status"] != "cancelled":
                event["status"] = "cancelled"
                self._record(f"cancel-{len(self._ledger) + 1}", "cancel_event", {"event_id": event_id}, event)
            return stable_json(event)

    def _read_back_create(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("create_event", identity)

    def _read_back_move(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("move_event", identity)

    def _read_back_cancel(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("cancel_event", identity)

    def tools(self) -> dict[str, Tool]:
        no_pagination = {
            "auth": "The in-memory calendar has no credentials.",
            "pagination": "The tool does not page results.",
            "rate_limits": "The in-memory calendar has no rate limit.",
        }
        return {
            "list_events": Tool(
                definition=ToolDef(
                    name="list_events",
                    version="1",
                    input_schema=object_schema(
                        {
                            "calendar_id": {"type": "string"},
                            "start": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                            "end": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        },
                        ("calendar_id",),
                    ),
                    output_schema=object_schema(
                        {"events": {"type": "array", "items": EVENT_SCHEMA}},
                        ("events",),
                    ),
                    side_effect=SideEffectKind.READ,
                    timeout_ms=1000,
                    permissions=("calendar:read",),
                    errors={"invalid_query": ErrorMeaning.NO_EFFECT},
                    not_applicable=no_pagination,
                ),
                function=self.list_events,
            ),
            "create_event": Tool(
                definition=ToolDef(
                    name="create_event",
                    version="1",
                    input_schema=object_schema(
                        {
                            "calendar_id": {"type": "string"},
                            "title": {"type": "string"},
                            "start": {"type": "string"},
                            "end": {"type": "string"},
                            "attendees": {
                                "anyOf": [
                                    {"type": "array", "items": {"type": "string"}},
                                    {"type": "null"},
                                ]
                            },
                        },
                        ("calendar_id", "title", "start", "end"),
                    ),
                    output_schema=EVENT_SCHEMA,
                    side_effect=SideEffectKind.WRITE,
                    timeout_ms=1000,
                    permissions=("calendar:write",),
                    identity_fields=("calendar_id", "title", "start"),
                    content_fields=("end", "attendees"),
                    idempotency=Idempotency.NONE,
                    effect_id_field="event_id",
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "invalid_event": ErrorMeaning.NO_EFFECT,
                        "invalid_time": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.create_event,
                read_back=self._read_back_create,
            ),
            "move_event": Tool(
                definition=ToolDef(
                    name="move_event",
                    version="1",
                    input_schema=object_schema(
                        {
                            "event_id": {"type": "string"},
                            "start": {"type": "string"},
                            "end": {"type": "string"},
                        },
                        ("event_id", "start", "end"),
                    ),
                    output_schema=EVENT_SCHEMA,
                    side_effect=SideEffectKind.WRITE,
                    timeout_ms=1000,
                    permissions=("calendar:write",),
                    identity_fields=("event_id",),
                    content_fields=("start", "end"),
                    idempotency=Idempotency.NATURAL,
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "event_not_found": ErrorMeaning.NO_EFFECT,
                        "invalid_event": ErrorMeaning.NO_EFFECT,
                        "invalid_time": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.move_event,
                read_back=self._read_back_move,
            ),
            "cancel_event": Tool(
                definition=ToolDef(
                    name="cancel_event",
                    version="1",
                    input_schema=object_schema({"event_id": {"type": "string"}}, ("event_id",)),
                    output_schema=EVENT_SCHEMA,
                    side_effect=SideEffectKind.WRITE,
                    timeout_ms=1000,
                    permissions=("calendar:write",),
                    identity_fields=("event_id",),
                    idempotency=Idempotency.NATURAL,
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={"event_not_found": ErrorMeaning.NO_EFFECT},
                    not_applicable=no_pagination,
                ),
                function=self.cancel_event,
                read_back=self._read_back_cancel,
            ),
        }
