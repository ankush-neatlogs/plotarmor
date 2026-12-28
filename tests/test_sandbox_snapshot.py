"""Snapshot restore must reproduce the full future behavior of every pack."""

from __future__ import annotations

import unittest
from typing import Any, Callable

from plotarmor.sandbox.calendar import CalendarPack
from plotarmor.sandbox.database import DatabasePack
from plotarmor.sandbox.email import EmailPack
from plotarmor.sandbox.files import FilesPack
from plotarmor.sandbox.payments import PaymentsPack
from plotarmor.sandbox.search import SearchPack
from plotarmor.sandbox.tickets import TicketsPack


def payments_state() -> dict:
    return {
        "orders": {
            "order-100": {"order_id": "order-100", "paid_minor": 5_000, "currency": "USD"}
        },
        "refunds": [],
    }


def tickets_state() -> dict:
    return {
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


def database_state() -> dict:
    return {
        "tables": {
            "users": [
                {"id": "u-1", "name": "Ada", "status": "active"},
                {"id": "u-2", "name": "Sam", "status": "active"},
            ]
        }
    }


def search_state() -> dict:
    return {
        "corpus": [
            {"id": "doc-1", "title": "Refund policy", "text": "How refunds work."},
            {"id": "doc-2", "title": "Refund limits", "text": "Refund caps."},
        ]
    }


def calendar_state() -> dict:
    return {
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


CASES: list[
    tuple[str, type[Any], Callable[[], dict | None], dict[str, Any], list[Callable[[Any], None]]]
] = [
    (
        "payments",
        PaymentsPack,
        payments_state,
        {"visibility_delay_ms": 50, "honors_idempotency_keys": False, "allow_over_refund": True},
        [
            lambda p: p.create_refund("order-100", 5_000, "USD", idempotency_key="k1"),
            lambda p: p.advance(10),
            lambda p: p.create_refund("order-100", 5_000, "USD", idempotency_key="k1"),
            lambda p: p.advance(40),
            lambda p: p.charge_order("order-100", 500, "USD", idempotency_key="c1"),
        ],
    ),
    (
        "email",
        EmailPack,
        lambda: None,
        {"visibility_delay_ms": 20},
        [
            lambda p: p.send_email(["a@example.test", "b@example.test"], "Hi", "Body"),
            lambda p: p.advance(10),
            lambda p: p.send_email(["a@example.test"], "Again", "Body"),
            lambda p: p.advance(10),
        ],
    ),
    (
        "tickets",
        TicketsPack,
        tickets_state,
        {"visibility_delay_ms": 30},
        [
            lambda p: p.update_ticket("ticket-1", priority="high"),
            lambda p: p.create_ticket("request-1", "Subject", "Body"),
            lambda p: p.add_comment("ticket-1", "Hello"),
            lambda p: p.close_ticket("ticket-1"),
        ],
    ),
    (
        "database",
        DatabasePack,
        database_state,
        {"visibility_delay_ms": 15},
        [
            lambda p: p.insert_row("users", "u-3", {"name": "Lee", "status": "active"}),
            lambda p: p.update_row("users", {"status": "active"}, {"status": "paused"}),
            lambda p: p.delete_row("users", {"id": "u-1"}),
            lambda p: p.advance(15),
            lambda p: p.update_row("users", {"status": "paused"}, {"status": "active"}),
        ],
    ),
    (
        "search",
        SearchPack,
        search_state,
        {},
        [
            lambda p: p.schedule_stale("refund", "doc-1", {"title": "Old"}),
            lambda p: p.schedule_missing("refund", "doc-2"),
            lambda p: p.search("refund", limit=10),
        ],
    ),
    (
        "calendar",
        CalendarPack,
        calendar_state,
        {"visibility_delay_ms": 25},
        [
            lambda p: p.move_event("event-1", "2025-01-01T11:00:00Z", "2025-01-01T12:00:00Z"),
            lambda p: p.create_event("work", "New", "2025-01-01T13:00:00Z", "2025-01-01T14:00:00Z"),
            lambda p: p.advance(25),
            lambda p: p.cancel_event("event-1"),
        ],
    ),
    (
        "files",
        FilesPack,
        lambda: {"files": {}},
        {"visibility_delay_ms": 5},
        [
            lambda p: p.write_file("docs/a.txt", "one"),
            lambda p: p.advance(5),
            lambda p: p.delete_file("docs/a.txt"),
            lambda p: p.write_file("docs/a.txt", "two"),
        ],
    ),
]


class SnapshotRestoreTests(unittest.TestCase):
    def test_every_pack_restores_from_snapshot_at_every_step(self) -> None:
        for name, pack_class, state, settings, steps in CASES:
            with self.subTest(pack=name):
                original = pack_class(state(), **settings)
                for index, step in enumerate(steps):
                    snapshot = original.snapshot()
                    restored = pack_class(snapshot)
                    self.assertEqual(restored.snapshot(), snapshot, f"step {index}")
                    step(original)
                    step(restored)
                    self.assertEqual(
                        original.snapshot(),
                        restored.snapshot(),
                        f"after step {index}",
                    )

    def test_payments_restores_idempotency_key_behavior(self) -> None:
        original = PaymentsPack(payments_state(), visibility_delay_ms=20)
        first = original.create_refund("order-100", 1_000, "USD", idempotency_key="k1")
        original.advance(20)
        restored = PaymentsPack(original.snapshot())
        second = restored.create_refund("order-100", 1_000, "USD", idempotency_key="k1")
        self.assertEqual(second, first)
        self.assertEqual(len(restored.ledger), 1)


if __name__ == "__main__":
    unittest.main()
