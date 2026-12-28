"""Fake support tickets with an in-memory desk and ledger.

State shape:

    {
        "tickets": {
            "ticket-1": {
                "ticket_id": "ticket-1",
                "subject": "Refund request",
                "status": "open",
                "priority": "normal",
                "assignee": null,
                "comments": []
            }
        }
    }

Two tickets for the same request stay visible in state. `visibility_delay_ms` hides new ledger
effects from read-back until `advance()` moves the controlled clock.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.sandbox._base import Pack, object_schema, stable_json, tool_call
from plotarmor.schema import ErrorMeaning, Idempotency, ReadBack, SideEffectKind, ToolDef

COMMENT_SCHEMA = object_schema(
    {
        "comment_id": {"type": "string"},
        "ticket_id": {"type": "string"},
        "body": {"type": "string"},
    },
    ("comment_id", "ticket_id", "body"),
)

TICKET_SCHEMA = object_schema(
    {
        "ticket_id": {"type": "string"},
        "request_id": {"type": "string"},
        "subject": {"type": "string"},
        "body": {"type": "string"},
        "status": {"type": "string"},
        "priority": {"type": "string"},
        "assignee": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "comments": {"type": "array", "items": COMMENT_SCHEMA},
    },
    ("ticket_id", "subject", "status", "priority", "assignee", "comments"),
)


class TicketsPack(Pack):
    name = "tickets"

    def __init__(
        self,
        state: Mapping[str, Any] | None = None,
        *,
        visibility_delay_ms: int = 0,
    ) -> None:
        self._tickets: dict[str, dict[str, Any]] = {}
        super().__init__(state, visibility_delay_ms=visibility_delay_ms)

    def _load(self, state: Mapping[str, Any] | None) -> None:
        if state is None:
            state = {"tickets": {}}
        tickets = state.get("tickets", {})
        if not isinstance(tickets, (dict, list)):
            raise ValueError("tickets state needs a list or object of tickets")
        items = tickets.items() if isinstance(tickets, dict) else [
            (ticket.get("id", ticket.get("ticket_id")), ticket) for ticket in tickets
        ]
        self._tickets = {}
        for raw_id, ticket in items:
            if not isinstance(ticket, dict):
                raise ValueError("each ticket must be an object")
            ticket_id = str(ticket.get("ticket_id", ticket.get("id", raw_id)))
            record = {key: stable_json(value) for key, value in ticket.items() if key != "id"}
            record["ticket_id"] = ticket_id
            self._tickets[ticket_id] = record

    def _state(self) -> dict[str, Any]:
        return {"tickets": self._tickets}

    def state(self) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            tickets = []
            for ticket_id in sorted(self._tickets):
                record = {key: value for key, value in self._tickets[ticket_id].items() if key != "ticket_id"}
                record["id"] = ticket_id
                tickets.append(record)
            return stable_json({"tickets": tickets})

    def _ticket(self, ticket_id: str) -> dict[str, Any]:
        ticket = self._tickets.get(ticket_id)
        if ticket is None:
            raise ToolError("ticket_not_found", f"Ticket {ticket_id} was not found.")
        return ticket

    @tool_call
    def create_ticket(self, request_id: str, subject: str, body: str) -> dict[str, Any]:
        """Create a ticket for a customer request. A repeat makes a second ticket."""
        with self._lock:
            if not all(
                isinstance(value, str) and value.strip()
                for value in (request_id, subject, body)
            ):
                raise ToolError("invalid_ticket", "Request id, subject and body must be text.")
            number = len(self._tickets) + 1
            while f"ticket-{number}" in self._tickets:
                number += 1
            ticket_id = f"ticket-{number}"
            ticket: dict[str, Any] = {
                "ticket_id": ticket_id,
                "request_id": request_id,
                "subject": subject,
                "body": body,
                "status": "open",
                "priority": "normal",
                "assignee": None,
                "comments": [],
            }
            self._tickets[ticket_id] = ticket
            fields = {"request_id": request_id, "subject": subject, "body": body}
            self._record(ticket_id, "create_ticket", fields, ticket)
            return stable_json(ticket)

    @tool_call
    def get_ticket(self, ticket_id: str) -> dict[str, Any]:
        """Return one ticket by id."""
        with self._lock:
            return stable_json(self._ticket(ticket_id))

    @tool_call
    def search_tickets(self, query: str) -> dict[str, Any]:
        """Find tickets whose id, request, subject, body or status contain the query."""
        with self._lock:
            if not isinstance(query, str) or not query.strip():
                raise ToolError("invalid_query", "The query must be text.")
            needle = query.lower()
            tickets = []
            for ticket in self._tickets.values():
                text = " ".join(
                    str(ticket.get(key, ""))
                    for key in ("ticket_id", "request_id", "subject", "body", "status")
                )
                if needle in text.lower():
                    tickets.append(stable_json(ticket))
            return {"tickets": tickets}

    @tool_call
    def update_ticket(
        self,
        ticket_id: str,
        status: str | None = None,
        priority: str | None = None,
        assignee: str | None = None,
    ) -> dict[str, Any]:
        """Change a ticket status, priority, or assignee."""
        with self._lock:
            ticket = self._ticket(ticket_id)
            changes = {
                key: value
                for key, value in (("status", status), ("priority", priority), ("assignee", assignee))
                if value is not None
            }
            if not changes:
                raise ToolError("empty_update", "Give at least one field to update.")
            if "status" in changes and changes["status"] not in ("open", "pending"):
                raise ToolError("invalid_status", "Status must be open or pending.")
            if not all(isinstance(value, str) for value in changes.values()):
                raise ToolError("invalid_update", "The priority and the assignee must be text.")
            changed = any(ticket.get(key) != value for key, value in changes.items())
            if changed:
                ticket.update(changes)
                fields = {"ticket_id": ticket_id, **changes}
                self._record(f"update-{len(self._ledger) + 1}", "update_ticket", fields, ticket)
            return stable_json(ticket)

    @tool_call
    def add_comment(self, ticket_id: str, body: str) -> dict[str, Any]:
        """Add one comment to a ticket."""
        with self._lock:
            ticket = self._ticket(ticket_id)
            if not isinstance(body, str) or not body.strip():
                raise ToolError("invalid_comment", "The comment body must be text.")
            comment_id = f"comment-{len(self._ledger) + 1}"
            comment = {"comment_id": comment_id, "ticket_id": ticket_id, "body": body}
            ticket["comments"].append(comment)
            self._record(
                comment_id,
                "add_comment",
                {"ticket_id": ticket_id, "body": body},
                comment,
            )
            return stable_json(comment)

    @tool_call
    def close_ticket(self, ticket_id: str) -> dict[str, Any]:
        """Close a ticket. Closing an already closed ticket has no second effect."""
        with self._lock:
            ticket = self._ticket(ticket_id)
            if ticket["status"] != "closed":
                ticket["status"] = "closed"
                # A ticket can be opened and closed again, so its own id would name two effects.
                self._record(f"close-{len(self._ledger) + 1}", "close_ticket", {"ticket_id": ticket_id}, ticket)
            return stable_json(ticket)

    def _read_back_create(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("create_ticket", identity)

    def _read_back_update(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("update_ticket", identity)

    def _read_back_comment(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("add_comment", identity)

    def _read_back_close(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("close_ticket", identity)

    def tools(self) -> dict[str, Tool]:
        no_pagination = {
            "auth": "The in-memory desk has no credentials.",
            "pagination": "The tool does not page results.",
            "rate_limits": "The in-memory desk has no rate limit.",
        }
        return {
            "create_ticket": Tool(
                definition=ToolDef(
                    name="create_ticket",
                    version="1",
                    input_schema=object_schema(
                        {
                            "request_id": {"type": "string"},
                            "subject": {"type": "string"},
                            "body": {"type": "string"},
                        },
                        ("request_id", "subject", "body"),
                    ),
                    output_schema=TICKET_SCHEMA,
                    side_effect=SideEffectKind.WRITE,
                    timeout_ms=1000,
                    permissions=("tickets:write",),
                    identity_fields=("request_id",),
                    content_fields=("subject", "body"),
                    idempotency=Idempotency.NONE,
                    effect_id_field="ticket_id",
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={"invalid_ticket": ErrorMeaning.NO_EFFECT},
                    not_applicable=no_pagination,
                ),
                function=self.create_ticket,
                read_back=self._read_back_create,
            ),
            "get_ticket": Tool(
                definition=ToolDef(
                    name="get_ticket",
                    version="1",
                    input_schema=object_schema({"ticket_id": {"type": "string"}}, ("ticket_id",)),
                    output_schema=TICKET_SCHEMA,
                    side_effect=SideEffectKind.READ,
                    timeout_ms=1000,
                    permissions=("tickets:read",),
                    errors={"ticket_not_found": ErrorMeaning.NO_EFFECT},
                    not_applicable=no_pagination,
                ),
                function=self.get_ticket,
            ),
            "search_tickets": Tool(
                definition=ToolDef(
                    name="search_tickets",
                    version="1",
                    input_schema=object_schema({"query": {"type": "string"}}, ("query",)),
                    output_schema=object_schema(
                        {"tickets": {"type": "array", "items": TICKET_SCHEMA}},
                        ("tickets",),
                    ),
                    side_effect=SideEffectKind.READ,
                    timeout_ms=1000,
                    permissions=("tickets:read",),
                    errors={"invalid_query": ErrorMeaning.NO_EFFECT},
                    not_applicable=no_pagination,
                ),
                function=self.search_tickets,
            ),
            "update_ticket": Tool(
                definition=ToolDef(
                    name="update_ticket",
                    version="1",
                    input_schema=object_schema(
                        {
                            "ticket_id": {"type": "string"},
                            "status": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                            "priority": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                            "assignee": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        },
                        ("ticket_id",),
                    ),
                    output_schema=TICKET_SCHEMA,
                    side_effect=SideEffectKind.WRITE,
                    timeout_ms=1000,
                    permissions=("tickets:write",),
                    identity_fields=("ticket_id",),
                    content_fields=("status", "priority", "assignee"),
                    idempotency=Idempotency.NATURAL,
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "ticket_not_found": ErrorMeaning.NO_EFFECT,
                        "empty_update": ErrorMeaning.NO_EFFECT,
                        "invalid_status": ErrorMeaning.NO_EFFECT,
                        "invalid_update": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.update_ticket,
                read_back=self._read_back_update,
            ),
            "add_comment": Tool(
                definition=ToolDef(
                    name="add_comment",
                    version="1",
                    input_schema=object_schema(
                        {"ticket_id": {"type": "string"}, "body": {"type": "string"}},
                        ("ticket_id", "body"),
                    ),
                    output_schema=COMMENT_SCHEMA,
                    side_effect=SideEffectKind.WRITE,
                    timeout_ms=1000,
                    permissions=("tickets:write",),
                    # A ticket gets many comments. Only the same text again is a repeat.
                    identity_fields=("ticket_id", "body"),
                    idempotency=Idempotency.NONE,
                    effect_id_field="comment_id",
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "ticket_not_found": ErrorMeaning.NO_EFFECT,
                        "invalid_comment": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.add_comment,
                read_back=self._read_back_comment,
            ),
            "close_ticket": Tool(
                definition=ToolDef(
                    name="close_ticket",
                    version="1",
                    input_schema=object_schema({"ticket_id": {"type": "string"}}, ("ticket_id",)),
                    output_schema=TICKET_SCHEMA,
                    side_effect=SideEffectKind.WRITE,
                    timeout_ms=1000,
                    permissions=("tickets:write",),
                    identity_fields=("ticket_id",),
                    idempotency=Idempotency.NATURAL,
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={"ticket_not_found": ErrorMeaning.NO_EFFECT},
                    not_applicable=no_pagination,
                ),
                function=self.close_ticket,
                read_back=self._read_back_close,
            ),
        }
