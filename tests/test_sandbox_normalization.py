from __future__ import annotations

import unittest

from plotarmor.interfaces import ToolError
from plotarmor.sandbox.calendar import CalendarPack
from plotarmor.sandbox.database import DatabasePack
from plotarmor.sandbox.files import FilesPack
from plotarmor.sandbox.search import SearchPack
from plotarmor.sandbox.tickets import TicketsPack


class SandboxNormalizationTest(unittest.TestCase):
    def test_all_lookup_packs_accept_model_forms(self) -> None:
        tickets = TicketsPack({"tickets": {"ticket-1": {"ticket_id": "ticket-1", "subject": "x", "status": "open", "priority": "normal", "assignee": None, "comments": []}}})
        self.assertEqual(len(tickets.search_tickets(" #TICKET-1 ")["tickets"]), 1)

        search = SearchPack({"corpus": [{"id": "doc-1", "title": "Alpha", "text": "Value"}]})
        self.assertEqual(search.search(" #DOC-1 ")["items"][0]["id"], "doc-1")

        database = DatabasePack({"tables": {"Orders": [{"id": "Order-1", "Status": "Open"}]}})
        self.assertEqual(database.query(" orders ", {"status": " open "})["rows"][0]["id"], "Order-1")

        files = FilesPack({"files": {"docs/a.txt": "a"}})
        self.assertEqual(files.list_files(" docs/")["files"], ["docs/a.txt"])

        calendar = CalendarPack({"events": {"event-1": {"event_id": "event-1", "calendar_id": "Work", "title": "x", "start": "2025-01-01T09:00:00", "end": "2025-01-01T10:00:00", "attendees": [], "status": "active"}}})
        self.assertEqual(len(calendar.list_events(" #work ", "2025-01-01T09:00:00+00:00")["events"]), 1)

    def test_unknown_containers_raise_clear_errors(self) -> None:
        with self.assertRaisesRegex(ToolError, "Available tables"):
            DatabasePack({"tables": {"orders": []}}).query("missing")
        with self.assertRaisesRegex(ToolError, "Available calendars"):
            CalendarPack({"events": {}}).list_events("primary")


if __name__ == "__main__":
    unittest.main()
