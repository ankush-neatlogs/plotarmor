"""Behavior checks for the fake calendar tool pack."""

from __future__ import annotations

import unittest

from plotarmor.interfaces import ToolError
from plotarmor.sandbox.calendar import CalendarPack


class CalendarPackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pack = CalendarPack()

    def test_create_list_cancel(self) -> None:
        created = self.pack.create_event(
            "work", "Sync", "2025-01-01T09:00:00Z", "2025-01-01T10:00:00Z", ["a@example.test"]
        )
        self.assertEqual(created["event_id"], "event-1")
        self.assertEqual(created["status"], "active")
        self.assertEqual(len(self.pack.list_events("work")["events"]), 1)
        self.assertEqual(self.pack.list_events("other")["events"], [])
        cancelled = self.pack.cancel_event("event-1")
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(self.pack.list_events("work")["events"][0]["status"], "cancelled")
        self.assertEqual(len(self.pack.ledger), 2)

    def test_double_booking_is_visible(self) -> None:
        self.pack.create_event("work", "First", "2025-01-01T09:00:00Z", "2025-01-01T10:00:00Z")
        self.pack.create_event("work", "Second", "2025-01-01T09:30:00Z", "2025-01-01T10:30:00Z")
        events = self.pack.list_events("work")["events"]
        self.assertEqual([event["title"] for event in events], ["First", "Second"])
        self.assertEqual(len(self.pack.ledger), 2)

    def test_errors_have_no_effect(self) -> None:
        cases = [
            (lambda: self.pack.create_event("", "Sync", "a", "b"), "invalid_event"),
            (lambda: self.pack.create_event("work", "Sync", "b", "a"), "invalid_time"),
            (lambda: self.pack.create_event("work", "Sync", "a", "b", [" "]), "invalid_event"),
            (lambda: self.pack.cancel_event("missing"), "event_not_found"),
        ]
        for call, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.pack.ledger, [])

    def test_repeated_cancel_has_one_effect(self) -> None:
        self.pack.create_event("work", "Sync", "2025-01-01T09:00:00Z", "2025-01-01T10:00:00Z")
        self.pack.cancel_event("event-1")
        self.pack.cancel_event("event-1")
        self.assertEqual(len(self.pack.ledger), 2)
        self.assertEqual([entry["tool"] for entry in self.pack.ledger], ["create_event", "cancel_event"])

    def test_read_back_and_slow_visibility(self) -> None:
        pack = CalendarPack(visibility_delay_ms=10)
        created = pack.create_event("work", "Sync", "2025-01-01T09:00:00Z", "2025-01-01T10:00:00Z")
        tool = pack.tools()["create_event"]
        assert tool.read_back is not None
        identity = {"calendar_id": "work", "title": "Sync", "start": "2025-01-01T09:00:00Z"}
        self.assertEqual(tool.read_back(identity), ())
        pack.advance(10)
        effects = tool.read_back(identity)
        self.assertEqual(len(effects), 1)
        self.assertEqual(effects[0].effect_id, "event-1")
        self.assertEqual(effects[0].result, created)

    def test_instances_and_snapshot(self) -> None:
        first = CalendarPack()
        second = CalendarPack()
        self.assertEqual(first.snapshot(), second.snapshot())
        first.create_event("work", "Sync", "a", "b")
        self.assertEqual(second.list_events("work")["events"], [])
        self.assertNotEqual(first.snapshot(), second.snapshot())
        self.assertEqual(first.snapshot(), first.snapshot())


if __name__ == "__main__":
    unittest.main()
