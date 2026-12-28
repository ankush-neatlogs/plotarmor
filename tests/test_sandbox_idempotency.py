"""ToolDef idempotency must match what a repeated call does in every pack setting."""

from __future__ import annotations

import unittest
from typing import Any, Callable

from plotarmor.interfaces import ToolError
from plotarmor.sandbox.calendar import CalendarPack
from plotarmor.sandbox.database import DatabasePack
from plotarmor.sandbox.email import EmailPack
from plotarmor.sandbox.files import FilesPack
from plotarmor.sandbox.payments import PaymentsPack
from plotarmor.sandbox.tickets import TicketsPack
from plotarmor.schema import Idempotency

PAYMENTS_STATE = {
    "orders": {
        "order-100": {"order_id": "order-100", "paid_minor": 5_000, "currency": "USD"}
    },
    "refunds": [],
}
TICKETS_STATE = {
    "tickets": {
        "ticket-1": {
            "ticket_id": "ticket-1",
            "subject": "Refund request",
            "status": "open",
            "priority": "normal",
            "assignee": None,
            "comments": [],
        }
    }
}
DATABASE_STATE = {
    "tables": {"users": [{"id": "u-1", "name": "Ada", "status": "active"}]}
}
CALENDAR_STATE = {
    "events": {
        "event-1": {
            "event_id": "event-1",
            "calendar_id": "work",
            "title": "Sync",
            "start": "2025-01-01T09:00:00Z",
            "end": "2025-01-01T10:00:00Z",
            "attendees": [],
            "status": "active",
        }
    }
}


def payments_tool_settings() -> list[tuple[str, dict[str, Any]]]:
    return [
        ("keys-on", {"honors_idempotency_keys": True}),
        ("keys-off", {"honors_idempotency_keys": False}),
    ]


def cases() -> list[tuple[str, Callable[[], Any], str, tuple[Any, ...], dict[str, Any]]]:
    out: list[tuple[str, Callable[[], Any], str, tuple[Any, ...], dict[str, Any]]] = []
    for label, settings in payments_tool_settings():
        out.extend(
            [
                (
                    f"payments/{label}/create_refund",
                    lambda s=settings: PaymentsPack(PAYMENTS_STATE, **s),
                    "create_refund",
                    ("order-100", 500, "USD"),
                    {"idempotency_key": "same"},
                ),
                (
                    f"payments/{label}/charge_order",
                    lambda s=settings: PaymentsPack(PAYMENTS_STATE, **s),
                    "charge_order",
                    ("order-100", 500, "USD"),
                    {"idempotency_key": "same"},
                ),
            ]
        )
    out.extend(
        [
            (
                "email/send_email",
                EmailPack,
                "send_email",
                (["a@example.test"], "Hi", "Body"),
                {},
            ),
            (
                "tickets/create_ticket",
                lambda: TicketsPack(TICKETS_STATE),
                "create_ticket",
                ("request-1", "Subject", "Body"),
                {},
            ),
            (
                "tickets/update_ticket",
                lambda: TicketsPack(TICKETS_STATE),
                "update_ticket",
                ("ticket-1",),
                {"priority": "high"},
            ),
            (
                "tickets/add_comment",
                lambda: TicketsPack(TICKETS_STATE),
                "add_comment",
                ("ticket-1", "Hello"),
                {},
            ),
            (
                "tickets/close_ticket",
                lambda: TicketsPack(TICKETS_STATE),
                "close_ticket",
                ("ticket-1",),
                {},
            ),
            (
                "database/insert_row",
                lambda: DatabasePack(DATABASE_STATE),
                "insert_row",
                ("users", "u-2", {"name": "Sam", "status": "active"}),
                {},
            ),
            (
                "database/update_row",
                lambda: DatabasePack(DATABASE_STATE),
                "update_row",
                ("users", {"status": "active"}, {"status": "paused"}),
                {},
            ),
            (
                "database/delete_row",
                lambda: DatabasePack(DATABASE_STATE),
                "delete_row",
                ("users", {"id": "u-1"}),
                {},
            ),
            (
                "calendar/create_event",
                lambda: CalendarPack(CALENDAR_STATE),
                "create_event",
                ("work", "New", "2025-01-01T11:00:00Z", "2025-01-01T12:00:00Z"),
                {},
            ),
            (
                "calendar/move_event",
                lambda: CalendarPack(CALENDAR_STATE),
                "move_event",
                ("event-1", "2025-01-01T11:00:00Z", "2025-01-01T12:00:00Z"),
                {},
            ),
            (
                "calendar/cancel_event",
                lambda: CalendarPack(CALENDAR_STATE),
                "cancel_event",
                ("event-1",),
                {},
            ),
            (
                "files/write_file",
                FilesPack,
                "write_file",
                ("docs/a.txt", "one"),
                {},
            ),
            (
                "files/delete_file",
                lambda: FilesPack({"files": {"docs/a.txt": "one"}}),
                "delete_file",
                ("docs/a.txt",),
                {},
            ),
        ]
    )
    return out


class IdempotencyDeclarationTests(unittest.TestCase):
    def test_every_write_tool_declaration_matches_repeated_call(self) -> None:
        for name, factory, tool_name, args, kwargs in cases():
            with self.subTest(case=name):
                pack = factory()
                tool = pack.tools()[tool_name]
                definition = tool.definition
                if definition.idempotency is Idempotency.KEY:
                    self.assertIsNotNone(definition.key_argument)
                else:
                    self.assertIsNone(definition.key_argument)
                refused = 0
                for _ in range(2):
                    try:
                        tool.function(*args, **kwargs)
                    except ToolError:
                        refused += 1
                effects = len(pack.ledger)
                if definition.idempotency is Idempotency.NONE:
                    self.assertEqual(effects, 2)
                elif definition.idempotency in (Idempotency.NATURAL, Idempotency.KEY):
                    self.assertEqual(effects, 1)
                else:  # neither: a repeat has no second effect, and gets an error instead of the answer
                    self.assertEqual((effects, refused), (1, 1))


if __name__ == "__main__":
    unittest.main()
