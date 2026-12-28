"""Every pack follows the ToolPack protocol: reset, state, effects, calls, and write_part."""

from __future__ import annotations

import random
import unittest
from typing import Any

from plotarmor.contract import Effect
from plotarmor.interfaces import ToolError
from plotarmor.sandbox import PACKS
from plotarmor.sandbox.calendar import CalendarPack
from plotarmor.sandbox.database import DatabasePack
from plotarmor.sandbox.email import EmailPack
from plotarmor.sandbox.files import FilesPack
from plotarmor.sandbox.payments import PaymentsPack
from plotarmor.sandbox.search import SearchPack
from plotarmor.sandbox.tickets import TicketsPack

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
    "tables": {
        "users": [
            {"id": "u-1", "name": "Ada", "status": "active"},
            {"id": "u-2", "name": "Sam", "status": "active"},
        ]
    }
}
SEARCH_STATE = {
    "corpus": [{"id": "doc-1", "title": "Refund policy", "text": "How refunds work."}]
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
FILES_STATE = {"files": {"docs/a.txt": "hello"}}

PACK_STATES: dict[str, Any] = {
    "payments": PAYMENTS_STATE,
    "email": None,
    "tickets": TICKETS_STATE,
    "database": DATABASE_STATE,
    "search": SEARCH_STATE,
    "calendar": CALENDAR_STATE,
    "files": FILES_STATE,
}

PACK_CLASSES = {
    "payments": PaymentsPack,
    "email": EmailPack,
    "tickets": TicketsPack,
    "database": DatabasePack,
    "search": SearchPack,
    "calendar": CalendarPack,
    "files": FilesPack,
}


class ToolPackProtocolTests(unittest.TestCase):
    def test_registry_classes_follow_the_protocol(self) -> None:
        self.assertEqual(PACKS, PACK_CLASSES)
        for name, pack_class in PACKS.items():
            with self.subTest(pack=name):
                pack = pack_class(PACK_STATES[name])
                self.assertEqual(pack.name, name)
                for method in ("reset", "state", "effects", "calls", "tools"):
                    self.assertTrue(callable(getattr(pack, method)))
                state = pack.state()
                self.assertIsInstance(state, dict)
                for collection, records in state.items():
                    self.assertIsInstance(collection, str)
                    self.assertIsInstance(records, list)
                    for record in records:
                        self.assertIsInstance(record, dict)
                        self.assertIn("id", record)

    def test_state_round_trips_through_reset_and_clears_logs(self) -> None:
        for name, pack_class in PACK_CLASSES.items():
            with self.subTest(pack=name):
                pack = pack_class(PACK_STATES[name])
                self._exercise(name, pack)
                state = pack.state()
                fresh = pack_class()
                fresh.reset(state)
                self.assertEqual(fresh.state(), state)
                self.assertEqual(list(fresh.effects()), [])
                self.assertEqual(list(fresh.calls()), [])
                before = fresh.snapshot()
                fresh.advance(7)
                self.assertEqual(fresh.now_ms, 7)
                fresh.reset(state)
                self.assertEqual(fresh.now_ms, 0)
                self.assertEqual(fresh.snapshot(), before)

    def _exercise(self, name: str, pack: Any) -> None:
        if name == "payments":
            pack.create_refund("order-100", 500, "USD", idempotency_key="k")
        elif name == "email":
            pack.send_email(["a@example.test"], "Hi", "Body")
        elif name == "tickets":
            pack.update_ticket("ticket-1", priority="high")
        elif name == "database":
            pack.update_row("users", {"status": "active"}, {"status": "paused"})
        elif name == "search":
            pack.schedule_stale("refund", "doc-1", {"title": "Old"})
        elif name == "calendar":
            pack.move_event("event-1", "2025-01-01T11:00:00Z", "2025-01-01T12:00:00Z")
        elif name == "files":
            pack.write_file("docs/b.txt", "new")

    def test_effects_report_written_records(self) -> None:
        pack = PaymentsPack(PAYMENTS_STATE)
        result = pack.create_refund("order-100", 500, "USD", idempotency_key="k1")
        effects = pack.effects()
        self.assertEqual(len(effects), 1)
        effect = effects[0]
        self.assertIsInstance(effect, Effect)
        self.assertEqual(effect.id, result["refund_id"])
        self.assertEqual(effect.tool, "create_refund")
        self.assertEqual(effect.idempotency_key, "k1")
        self.assertEqual(effect.fields["order_id"], "order-100")
        self.assertEqual(effect.fields["amount_minor"], 500)
        pack.reset(pack.state())
        self.assertEqual(list(pack.effects()), [])

    def test_write_part_makes_a_partial_write_and_raises(self) -> None:
        email = EmailPack()
        tool = email.tools()["send_email"]
        self.assertIsNotNone(tool.write_part)
        assert tool.write_part is not None
        with self.assertRaises(ToolError) as caught:
            tool.write_part(
                {
                    "to": ["a@example.test", "b@example.test", "c@example.test"],
                    "subject": "Hi",
                    "body": "Body",
                },
                random.Random(7),
            )
        self.assertEqual(caught.exception.code, "partial_write")
        messages = email.list_sent()["messages"]
        self.assertEqual(len(messages), 1)
        self.assertEqual(len(messages[0]["delivered_to"]), 1)
        write_call = [call for call in email.calls() if call.tool == "send_email"][-1]
        self.assertTrue(write_call.wrote)
        assert write_call.error is not None
        self.assertEqual(write_call.error.code, "partial_write")

        database = DatabasePack(DATABASE_STATE)
        update = database.tools()["update_row"]
        self.assertIsNotNone(update.write_part)
        assert update.write_part is not None
        with self.assertRaises(ToolError) as caught:
            update.write_part(
                {"table": "users", "where": {"status": "active"}, "values": {"status": "paused"}},
                random.Random(7),
            )
        self.assertEqual(caught.exception.code, "partial_write")
        rows = database.state()["users"]
        paused = [row for row in rows if row["status"] == "paused"]
        self.assertEqual(len(paused), 1)
        self.assertEqual(len(database.effects()), 1)


if __name__ == "__main__":
    unittest.main()
