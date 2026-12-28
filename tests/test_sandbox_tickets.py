"""Behavior checks for the fake support ticket tool pack."""

from __future__ import annotations

import unittest

from plotarmor.interfaces import FoundEffect, ToolError
from plotarmor.sandbox.tickets import TicketsPack


def ticket(ticket_id: str, subject: str = "Refund request") -> dict:
    return {
        "ticket_id": ticket_id,
        "subject": subject,
        "status": "open",
        "priority": "normal",
        "assignee": None,
        "comments": [],
    }


def state() -> dict:
    return {"tickets": {"ticket-1": ticket("ticket-1")}}


class TicketsPackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pack = TicketsPack(state())

    def test_read_update_comment_and_close(self) -> None:
        self.assertEqual(self.pack.get_ticket("ticket-1")["status"], "open")
        updated = self.pack.update_ticket("ticket-1", priority="high", assignee="sam")
        self.assertEqual(updated["priority"], "high")
        self.assertEqual(updated["assignee"], "sam")
        comment = self.pack.add_comment("ticket-1", "We are on it.")
        self.assertEqual(comment["comment_id"], "comment-2")
        self.assertEqual(self.pack.get_ticket("ticket-1")["comments"], [comment])
        closed = self.pack.close_ticket("ticket-1")
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(len(self.pack.ledger), 3)
        self.assertEqual([entry["order"] for entry in self.pack.ledger], [1, 2, 3])

    def test_errors_have_no_effect(self) -> None:
        cases = [
            (lambda: self.pack.get_ticket("missing"), "ticket_not_found"),
            (lambda: self.pack.update_ticket("missing", priority="high"), "ticket_not_found"),
            (lambda: self.pack.update_ticket("ticket-1"), "empty_update"),
            (lambda: self.pack.update_ticket("ticket-1", status="closed"), "invalid_status"),
            (lambda: self.pack.add_comment("missing", "x"), "ticket_not_found"),
            (lambda: self.pack.add_comment("ticket-1", "  "), "invalid_comment"),
            (lambda: self.pack.close_ticket("missing"), "ticket_not_found"),
        ]
        for call, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.pack.ledger, [])
        self.assertEqual(self.pack.get_ticket("ticket-1")["status"], "open")

    def test_repeated_natural_writes_have_one_effect(self) -> None:
        self.pack.update_ticket("ticket-1", priority="high")
        self.pack.update_ticket("ticket-1", priority="high")
        self.assertEqual(len(self.pack.ledger), 1)
        self.pack.close_ticket("ticket-1")
        self.pack.close_ticket("ticket-1")
        self.assertEqual(len(self.pack.ledger), 2)
        self.assertEqual([entry["tool"] for entry in self.pack.ledger], ["update_ticket", "close_ticket"])

    def test_two_tickets_for_one_request_stay_in_state(self) -> None:
        state_data = {
            "tickets": {
                "ticket-1": ticket("ticket-1", "Refund request"),
                "ticket-2": ticket("ticket-2", "Refund request"),
            }
        }
        pack = TicketsPack(state_data)
        self.assertEqual(pack.snapshot()["tickets"]["ticket-1"]["subject"], "Refund request")
        self.assertEqual(pack.snapshot()["tickets"]["ticket-2"]["subject"], "Refund request")
        pack.close_ticket("ticket-1")
        self.assertEqual(pack.get_ticket("ticket-2")["status"], "open")

    def test_create_ticket_twice_for_one_request_and_search(self) -> None:
        pack = TicketsPack()
        first = pack.create_ticket("request-42", "Refund request", "Please refund order-100.")
        second = pack.create_ticket("request-42", "Refund request", "Please refund order-100.")
        self.assertEqual(first["ticket_id"], "ticket-1")
        self.assertEqual(second["ticket_id"], "ticket-2")
        snapshot = pack.snapshot()
        self.assertEqual(snapshot["tickets"]["ticket-1"]["request_id"], "request-42")
        self.assertEqual(snapshot["tickets"]["ticket-2"]["request_id"], "request-42")
        found = pack.search_tickets("order-100")
        self.assertEqual([item["ticket_id"] for item in found["tickets"]], ["ticket-1", "ticket-2"])
        self.assertEqual(pack.search_tickets("missing")["tickets"], [])

    def test_create_ticket_errors_and_read_back(self) -> None:
        pack = TicketsPack(visibility_delay_ms=10)
        for call, code in [
            (lambda: pack.create_ticket("", "s", "b"), "invalid_ticket"),
            (lambda: pack.create_ticket("r", "", "b"), "invalid_ticket"),
            (lambda: pack.create_ticket("r", "s", " "), "invalid_ticket"),
            (lambda: pack.search_tickets(" "), "invalid_query"),
        ]:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(pack.ledger, [])
        created = pack.create_ticket("request-42", "Refund request", "Body")
        tool = pack.tools()["create_ticket"]
        assert tool.read_back is not None
        self.assertEqual(tool.read_back({"request_id": "request-42"}), ())
        pack.advance(10)
        effects = tool.read_back({"request_id": "request-42"})
        self.assertEqual(len(effects), 1)
        self.assertEqual(effects[0].result, created)
        self.assertEqual(effects[0].effect_id, "ticket-1")

    def test_read_back_matches_ledger_after_visibility(self) -> None:
        pack = TicketsPack(state(), visibility_delay_ms=10)
        updated = pack.update_ticket("ticket-1", priority="high")
        comment = pack.add_comment("ticket-1", "Hello")
        closed = pack.close_ticket("ticket-1")
        tools = pack.tools()
        for tool_name in ("update_ticket", "add_comment", "close_ticket"):
            assert tools[tool_name].read_back is not None
            self.assertEqual(tools[tool_name].read_back({"ticket_id": "ticket-1"}), ())
        pack.advance(10)
        update_effects = tools["update_ticket"].read_back({"ticket_id": "ticket-1"})
        self.assertEqual(len(update_effects), 1)
        self.assertEqual(update_effects[0].result, updated)
        comment_effects = tools["add_comment"].read_back({"ticket_id": "ticket-1"})
        self.assertEqual(comment_effects, (FoundEffect("comment-2", {"ticket_id": "ticket-1", "body": "Hello"}, comment),))
        close_effects = tools["close_ticket"].read_back({"ticket_id": "ticket-1"})
        self.assertEqual(close_effects[0].result, closed)
        self.assertEqual(close_effects[0].effect_id, "close-3")
        self.assertEqual(len(pack.ledger), 3)

    def test_update_effect_fields_hold_only_written_fields(self) -> None:
        self.pack.update_ticket("ticket-1", priority="high")
        tool = self.pack.tools()["update_ticket"]
        assert tool.read_back is not None
        effects = tool.read_back({"ticket_id": "ticket-1"})
        self.assertEqual(effects[0].fields, {"ticket_id": "ticket-1", "priority": "high"})
        self.pack.update_ticket("ticket-1", status="pending", assignee="sam")
        effects = tool.read_back({"ticket_id": "ticket-1"})
        self.assertEqual(
            effects[1].fields,
            {"ticket_id": "ticket-1", "status": "pending", "assignee": "sam"},
        )

    def test_instances_and_snapshot(self) -> None:
        first = TicketsPack(state())
        second = TicketsPack(state())
        self.assertEqual(first.snapshot(), second.snapshot())
        first.update_ticket("ticket-1", priority="high")
        self.assertEqual(second.get_ticket("ticket-1")["priority"], "normal")
        self.assertNotEqual(first.snapshot(), second.snapshot())
        self.assertEqual(first.snapshot(), first.snapshot())

    def test_update_refuses_what_is_not_text(self) -> None:
        """ToolCert found that a number was stored, and that the answer then broke its own schema."""
        for change in ({"priority": 1}, {"assignee": 7}):
            with self.subTest(change), self.assertRaises(ToolError) as raised:
                self.pack.update_ticket("ticket-1", **change)  # type: ignore[arg-type]
            self.assertEqual(raised.exception.code, "invalid_update")
        self.assertEqual(self.pack.ledger, [])

    def test_closing_twice_makes_two_effects_with_their_own_ids(self) -> None:
        self.pack.close_ticket("ticket-1")
        self.pack.update_ticket("ticket-1", status="open")
        self.pack.close_ticket("ticket-1")
        ids = [effect.id for effect in self.pack.effects()]
        self.assertEqual(len(set(ids)), 3, ids)


if __name__ == "__main__":
    unittest.main()
