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
        with self.assertRaises(ToolError) as error:
            self.pack.list_events("other")
        self.assertEqual(error.exception.code, "calendar_not_found")

        cancelled = self.pack.cancel_event("event-1")
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(self.pack.list_events("work")["events"][0]["status"], "cancelled")
        self.assertEqual(len(self.pack.ledger), 2)

    def test_move_event_and_read_back(self) -> None:
        created = self.pack.create_event(
            "work", "Sync", "2025-01-01T09:00:00Z", "2025-01-01T10:00:00Z"
        )
        moved = self.pack.move_event("event-1", "2025-01-01T11:00:00Z", "2025-01-01T12:00:00Z")
        self.assertEqual(moved["start"], "2025-01-01T11:00:00Z")
        self.assertEqual(self.pack.list_events("work")["events"][0]["start"], "2025-01-01T11:00:00Z")
        self.pack.move_event("event-1", "2025-01-01T11:00:00Z", "2025-01-01T12:00:00Z")
        self.assertEqual(len(self.pack.ledger), 2)
        self.assertEqual(self.pack.ledger[1]["tool"], "move_event")
        pack = CalendarPack(visibility_delay_ms=10)
        created = pack.create_event(
            "work", "Sync", "2025-01-01T09:00:00Z", "2025-01-01T10:00:00Z"
        )
        pack.move_event("event-1", "2025-01-01T11:00:00Z", "2025-01-01T12:00:00Z")
        read_back = pack.tools()["move_event"].read_back
        assert read_back is not None
        self.assertEqual(read_back({"event_id": "event-1"}), ())
        pack.advance(10)
        effects = read_back({"event_id": "event-1"})
        self.assertEqual(len(effects), 1)
        self.assertEqual(effects[0].result["start"], "2025-01-01T11:00:00Z")
        self.assertNotEqual(effects[0].result, created)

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
            (lambda: self.pack.move_event("missing", "a", "b"), "event_not_found"),
        ]
        for call, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.pack.ledger, [])
        self.pack.create_event("work", "Sync", "2025-01-01T09:00:00Z", "2025-01-01T10:00:00Z")
        for call, code in [
            (lambda: self.pack.move_event("event-1", "", "b"), "invalid_event"),
            (lambda: self.pack.move_event("event-1", "b", "a"), "invalid_time"),
        ]:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(len(self.pack.ledger), 1)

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
        first.create_event("work", "Sync", "2025-01-01T09:00:00Z", "2025-01-01T10:00:00Z")

        with self.assertRaises(ToolError):
            second.list_events("work")

        self.assertNotEqual(first.snapshot(), second.snapshot())
        self.assertEqual(first.snapshot(), first.snapshot())

    def test_list_refuses_what_is_not_text(self) -> None:
        """ToolCert found that a number got an empty list, which looks like a free calendar."""
        for arguments in ({"calendar_id": 1}, {"calendar_id": "work", "start": 1}):
            with self.subTest(arguments), self.assertRaises(ToolError) as raised:
                self.pack.list_events(**arguments)  # type: ignore[arg-type]
            self.assertEqual(raised.exception.code, "invalid_query")

    def test_every_write_to_one_event_has_its_own_effect_id(self) -> None:
        """With the id of the event, the referee could not read a run that made and cancelled it."""
        self.pack.create_event("work", "Sync", "2025-01-01T09", "2025-01-01T10")
        self.pack.move_event("event-1", "2025-01-02T09", "2025-01-02T10")
        self.pack.move_event("event-1", "2025-01-03T09", "2025-01-03T10")
        self.pack.cancel_event("event-1")
        ids = [effect.id for effect in self.pack.effects()]
        self.assertEqual(len(set(ids)), 4, ids)


if __name__ == "__main__":
    unittest.main()
