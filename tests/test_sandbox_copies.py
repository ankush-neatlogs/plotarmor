"""Packs copy nested JSON deeply on input and output."""

from __future__ import annotations

import unittest

from plotarmor.sandbox.calendar import CalendarPack
from plotarmor.sandbox.database import DatabasePack
from plotarmor.sandbox.email import EmailPack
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
    "tables": {"users": [{"id": "u-1", "name": "Ada", "status": "active"}]}
}
SEARCH_STATE = {
    "corpus": [{"id": "doc-1", "title": "Refund policy", "text": "How refunds work."}]
}


class DeepCopyTests(unittest.TestCase):
    def test_email_does_not_share_recipient_lists(self) -> None:
        pack = EmailPack()
        to = ["a@example.test"]
        result = pack.send_email(to, "Hi", "Body")
        to.append("b@example.test")
        result["to"].append("c@example.test")
        result["delivered_to"].append("d@example.test")
        message = pack.list_sent()["messages"][0]
        self.assertEqual(message["to"], ["a@example.test"])
        self.assertEqual(message["delivered_to"], ["a@example.test"])
        message["to"].append("changed@example.test")
        self.assertEqual(pack.list_sent()["messages"][0]["to"], ["a@example.test"])

    def test_tickets_do_not_share_nested_comments(self) -> None:
        pack = TicketsPack(TICKETS_STATE)
        ticket = pack.get_ticket("ticket-1")
        ticket["comments"].append({"comment_id": "x"})
        self.assertEqual(pack.get_ticket("ticket-1")["comments"], [])
        created = pack.create_ticket("request-1", "Subject", "Body")
        created["comments"].append({"comment_id": "y"})
        self.assertEqual(pack.get_ticket(created["ticket_id"])["comments"], [])
        pack.add_comment("ticket-1", "Hello")
        ticket = pack.get_ticket("ticket-1")
        ticket["comments"][0]["body"] = "changed"
        self.assertEqual(pack.get_ticket("ticket-1")["comments"][0]["body"], "Hello")
        snapshot = pack.state()
        snapshot["tickets"][0]["comments"].append({"comment_id": "z"})
        self.assertEqual(len(pack.get_ticket("ticket-1")["comments"]), 1)

    def test_database_does_not_share_rows_or_values(self) -> None:
        pack = DatabasePack(DATABASE_STATE)
        rows = pack.query("users")["rows"]
        rows[0]["name"] = "Changed"
        self.assertEqual(pack.query("users")["rows"][0]["name"], "Ada")
        values = {"name": "Lee", "status": "active"}
        row = pack.insert_row("users", "u-2", values)
        values["name"] = "Changed"
        row["name"] = "Changed"
        self.assertEqual(pack.query("users", {"id": "u-2"})["rows"][0]["name"], "Lee")
        result = pack.update_row("users", {"id": "u-1"}, {"name": "New"})
        result["rows"][0]["name"] = "Changed"
        result["updated_ids"].append("x")
        self.assertEqual(pack.query("users", {"id": "u-1"})["rows"][0]["name"], "New")
        deleted = pack.delete_row("users", {"id": "u-1"})
        deleted["deleted_ids"].append("x")
        self.assertEqual(pack.state(), pack.state())

    def test_calendar_does_not_share_attendees(self) -> None:
        pack = CalendarPack()
        attendees = ["a@example.test"]
        event = pack.create_event(
            "work", "Sync", "2025-01-01T09:00:00Z", "2025-01-01T10:00:00Z", attendees
        )
        attendees.append("b@example.test")
        event["attendees"].append("c@example.test")
        listed = pack.list_events("work")["events"]
        self.assertEqual(listed[0]["attendees"], ["a@example.test"])
        listed[0]["attendees"].append("d@example.test")
        self.assertEqual(pack.list_events("work")["events"][0]["attendees"], ["a@example.test"])

    def test_search_does_not_share_scheduled_replacements(self) -> None:
        pack = SearchPack(SEARCH_STATE)
        replacement = {"title": "Old"}
        pack.schedule_stale("refund", "doc-1", replacement)
        replacement["title"] = "Changed"
        page = pack.search("refund")
        self.assertEqual(page["items"][0]["title"], "Old")
        page["items"][0]["title"] = "Changed"
        self.assertEqual(pack.search("refund")["items"][0]["title"], "Old")

    def test_payments_outputs_and_snapshots_are_copies(self) -> None:
        pack = PaymentsPack(PAYMENTS_STATE)
        order = pack.get_order("order-100")
        order["currency"] = "EUR"
        self.assertEqual(pack.get_order("order-100")["currency"], "USD")
        refund = pack.create_refund("order-100", 500, "USD")
        refund["amount_minor"] = 1
        self.assertEqual(pack.list_refunds()["refunds"][0]["amount_minor"], 500)
        ledger = pack.ledger
        ledger[0]["fields"]["amount_minor"] = 1
        self.assertEqual(pack.ledger[0]["fields"]["amount_minor"], 500)
        snapshot = pack.snapshot()
        snapshot["refunds"][0]["amount_minor"] = 1
        self.assertEqual(pack.snapshot()["refunds"][0]["amount_minor"], 500)


if __name__ == "__main__":
    unittest.main()
