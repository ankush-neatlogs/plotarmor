"""Check every pack ToolDef against its function and a real example result."""

from __future__ import annotations

import inspect
import unittest

from plotarmor.sandbox import PACKS
from plotarmor.sandbox.calendar import CalendarPack
from plotarmor.sandbox.database import DatabasePack
from plotarmor.sandbox.email import EmailPack
from plotarmor.sandbox.files import FilesPack
from plotarmor.sandbox.payments import PaymentsPack
from plotarmor.sandbox.search import SearchPack
from plotarmor.sandbox.tickets import TicketsPack
from plotarmor.schema.jsonschema import mismatches, unsupported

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

STATE_BY_PACK = {
    "payments": PAYMENTS_STATE,
    "email": None,
    "tickets": TICKETS_STATE,
    "database": DATABASE_STATE,
    "search": SEARCH_STATE,
    "calendar": CALENDAR_STATE,
    "files": FILES_STATE,
}

EXAMPLES = {
    ("payments", "get_order"): (PaymentsPack(PAYMENTS_STATE), ("order-100",), {}),
    ("payments", "list_refunds"): (PaymentsPack(PAYMENTS_STATE), (), {}),
    ("payments", "create_refund"): (PaymentsPack(PAYMENTS_STATE), ("order-100", 500, "USD"), {}),
    ("payments", "charge_order"): (PaymentsPack(PAYMENTS_STATE), ("order-100", 500, "USD"), {}),
    ("email", "send_email"): (EmailPack(), (["a@example.test"], "Hi", "Body"), {}),
    ("email", "list_sent"): (EmailPack(), (), {}),
    ("tickets", "create_ticket"): (
        TicketsPack(TICKETS_STATE),
        ("request-42", "Refund request", "Body"),
        {},
    ),
    ("tickets", "get_ticket"): (TicketsPack(TICKETS_STATE), ("ticket-1",), {}),
    ("tickets", "search_tickets"): (TicketsPack(TICKETS_STATE), ("Refund",), {}),
    ("tickets", "update_ticket"): (
        TicketsPack(TICKETS_STATE),
        ("ticket-1",),
        {"priority": "high"},
    ),
    ("tickets", "add_comment"): (TicketsPack(TICKETS_STATE), ("ticket-1", "Hello"), {}),
    ("tickets", "close_ticket"): (TicketsPack(TICKETS_STATE), ("ticket-1",), {}),
    ("database", "query"): (DatabasePack(DATABASE_STATE), ("users",), {}),
    ("database", "insert_row"): (
        DatabasePack(DATABASE_STATE),
        ("users", "u-3", {"name": "Lee", "status": "active"}),
        {},
    ),
    ("database", "update_row"): (
        DatabasePack(DATABASE_STATE),
        ("users", {"status": "active"}, {"status": "paused"}),
        {},
    ),
    ("database", "delete_row"): (
        DatabasePack(DATABASE_STATE),
        ("users", {"id": "u-1"}),
        {},
    ),
    ("search", "search"): (SearchPack(SEARCH_STATE), ("refund",), {"limit": 2}),
    ("calendar", "list_events"): (CalendarPack(CALENDAR_STATE), ("work",), {}),
    ("calendar", "create_event"): (
        CalendarPack(CALENDAR_STATE),
        ("work", "New", "2025-01-01T11:00:00Z", "2025-01-01T12:00:00Z"),
        {},
    ),
    ("calendar", "move_event"): (
        CalendarPack(CALENDAR_STATE),
        ("event-1", "2025-01-01T11:00:00Z", "2025-01-01T12:00:00Z"),
        {},
    ),
    ("calendar", "cancel_event"): (CalendarPack(CALENDAR_STATE), ("event-1",), {}),
    ("files", "read_file"): (FilesPack(FILES_STATE), ("docs/a.txt",), {}),
    ("files", "write_file"): (FilesPack(FILES_STATE), ("docs/a.txt", "new"), {}),
    ("files", "list_files"): (FilesPack(FILES_STATE), (), {}),
    ("files", "delete_file"): (FilesPack(FILES_STATE), ("docs/a.txt",), {}),
}


class SandboxContractTests(unittest.TestCase):
    def test_packs_registry_has_seven_systems(self) -> None:
        self.assertEqual(
            set(PACKS),
            {"payments", "email", "tickets", "database", "search", "calendar", "files"},
        )
        self.assertEqual(len(set(PACKS.values())), 7)

    def test_every_tool_definition_matches_function_and_example(self) -> None:
        checked = 0
        for pack_name, pack_class in PACKS.items():
            pack = pack_class(STATE_BY_PACK[pack_name])
            for name, tool in pack.tools().items():
                checked += 1
                with self.subTest(pack=pack_name, tool=name):
                    definition = tool.definition
                    definition.validate()
                    self.assertEqual(definition.name, name)
                    self.assertEqual(unsupported(definition.input_schema), ())
                    if definition.output_schema is not None:
                        self.assertEqual(unsupported(definition.output_schema), ())
                    signature = inspect.signature(tool.function)
                    properties = definition.input_schema["properties"]
                    self.assertEqual(tuple(signature.parameters), tuple(properties))
                    required = {
                        parameter.name
                        for parameter in signature.parameters.values()
                        if parameter.default is inspect.Parameter.empty
                    }
                    self.assertEqual(set(definition.input_schema.get("required", ())), required)
                    if definition.key_argument is not None:
                        self.assertIs(signature.parameters[definition.key_argument].default, None)
                    example_pack, args, kwargs = EXAMPLES[(pack_name, name)]
                    result = example_pack.tools()[name].function(*args, **kwargs)
                    if definition.output_schema is not None:
                        self.assertEqual(mismatches(definition.output_schema, result), ())
                    if definition.writes:
                        self.assertTrue(definition.identity_fields)
                        self.assertIsNotNone(definition.read_back)
                        self.assertIsNotNone(tool.read_back)
                    if definition.pagination is not None:
                        self.assertIn(
                            definition.pagination.cursor_argument,
                            signature.parameters,
                        )
        self.assertEqual(checked, len(EXAMPLES))

    def test_no_definition_has_unsupported_schema_keyword(self) -> None:
        for pack_name, pack_class in PACKS.items():
            pack = pack_class(STATE_BY_PACK[pack_name])
            for tool in pack.tools().values():
                self.assertEqual(unsupported(tool.definition.input_schema), ())
                if tool.definition.output_schema is not None:
                    self.assertEqual(unsupported(tool.definition.output_schema), ())


if __name__ == "__main__":
    unittest.main()
