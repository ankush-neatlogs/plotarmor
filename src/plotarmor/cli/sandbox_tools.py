"""How ToolCert tests the tools of the fake systems. It is also the example to copy for your own tools."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from plotarmor.sandbox import PACKS, PaymentsPack
from plotarmor.schema import SideEffectKind
from plotarmor.toolcert import Policy, ToolTest

BROKEN = "broken-refund"  # not a pack: the refund tool of a payment system that ignores its key
NAMES = (*PACKS, BROKEN)

_Example = tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]


def sandbox_tests(name: str) -> list[ToolTest]:
    """One test for each tool of a pack. Each tool gets a system of its own."""
    if name == BROKEN:
        good = _test("payments", "create_refund", PaymentsPack(_STATE["payments"]))
        broken = PaymentsPack(_STATE["payments"], honors_idempotency_keys=False)
        test = _test("payments", "create_refund", broken)
        # It says that it honors its key, as the good one does, and does not.
        return [replace(test, tool=replace(test.tool, definition=good.tool.definition))]
    make: Callable[[Any], Any] = PACKS[name]
    return [_test(name, tool, make(_STATE[name])) for tool in make(_STATE[name]).tools()]


def _test(name: str, tool: str, pack: Any) -> ToolTest:
    examples, failures = _EXAMPLES[tool]
    made = pack.tools()[tool]
    return ToolTest(
        tool=made,
        environment="sandbox",
        examples=examples,
        failures=failures,
        state=pack.state,
        policy=Policy(tuple(SideEffectKind), made.definition.permissions),
        all_items=(lambda _: _STATE["search"]["corpus"]) if tool == "search" else None,
        now_ms=lambda: pack.now_ms,
        wait_ms=pack.advance,
    )


def _ticket(n: int) -> dict[str, Any]:
    return {
        "ticket_id": f"ticket-{n}", "subject": "Lamp broken", "status": "open", "priority": "normal",
        "assignee": None, "comments": [],
    }  # fmt: skip


def _event(n: int) -> dict[str, Any]:
    return {
        "event_id": f"event-{n}", "calendar_id": "work", "title": "Sync", "attendees": [], "status": "active",
        "start": f"2030-01-0{n}T09:00:00Z", "end": f"2030-01-0{n}T10:00:00Z",
    }  # fmt: skip


_STATE: dict[str, Any] = {
    "payments": {
        "orders": {o: {"order_id": o, "paid_minor": 5000, "currency": "USD"} for o in ("order-1", "order-2")}
    },
    "email": {"messages": []},
    "tickets": {"tickets": {f"ticket-{n}": _ticket(n) for n in (1, 2)}},
    "database": {"tables": {"users": [{"id": "u-1", "status": "new"}, {"id": "u-2", "status": "new"}]}},
    "search": {"corpus": [{"id": f"doc-{n}", "title": f"Refund rule {n}", "text": "..."} for n in range(5)]},
    "calendar": {"events": {f"event-{n}": _event(n) for n in (1, 2)}},
    "files": {"files": {"a.txt": "one", "b.txt": "two"}},
}


def _money(order_id: str = "order-1", amount_minor: int = 100, currency: str = "USD") -> dict[str, Any]:
    return {"order_id": order_id, "amount_minor": amount_minor, "currency": currency}


def _mail(to: str) -> dict[str, Any]:
    return {"to": [to], "subject": "Your order", "body": "It is on its way."}


def _meeting(title: str, end: str = "2030-02-01T10:00:00Z") -> dict[str, Any]:
    return {"calendar_id": "work", "title": title, "start": "2030-02-01T09:00:00Z", "end": end}


def _move(event_id: str, start: str = "2030-03-01T09:00:00Z") -> dict[str, Any]:
    return {"event_id": event_id, "start": start, "end": "2030-03-01T10:00:00Z"}


def _row(table: str = "users", row_id: str = "u-3") -> dict[str, Any]:
    return {"table": table, "row_id": row_id, "values": {"status": "new"}}


def _update(table: str = "users", row_id: str = "u-1", **values: Any) -> dict[str, Any]:
    return {"table": table, "where": {"id": row_id}, "values": values}


_NO_ORDER = {
    "order_not_found": _money("order-9"),
    "currency_mismatch": _money(currency="EUR"),
    "invalid_amount": _money(amount_minor=0),
}
_NO_TICKET = {"ticket_not_found": {"ticket_id": "ticket-9"}}
_REQUEST = {"request_id": "request-1", "subject": "Lamp broken", "body": "It arrived in two parts."}

# Tool -> examples that work, and calls that must fail with a code.
_EXAMPLES: dict[str, _Example] = {
    "get_order": ([{"order_id": "order-1"}], {"order_not_found": {"order_id": "order-9"}}),
    "list_refunds": ([{}], {}),
    "create_refund": ([_money(), _money("order-2")], {**_NO_ORDER, "over_refund": _money(amount_minor=9999)}),
    "charge_order": ([_money(), _money("order-2")], _NO_ORDER),
    "send_email": (
        [_mail("ada@example.test"), _mail("sam@example.test")],
        {"invalid_recipient": _mail(" ")},
    ),
    "list_sent": ([{}], {}),
    "create_ticket": ([_REQUEST], {"invalid_ticket": {**_REQUEST, "subject": " "}}),
    "get_ticket": ([{"ticket_id": "ticket-1"}], _NO_TICKET),
    "search_tickets": ([{"query": "lamp"}], {"invalid_query": {"query": " "}}),
    "update_ticket": (
        [{"ticket_id": "ticket-1", "status": "pending"}, {"ticket_id": "ticket-2", "priority": "high"}],
        {
            "ticket_not_found": {"ticket_id": "ticket-9", "status": "open"},
            "empty_update": {"ticket_id": "ticket-1"},
            "invalid_status": {"ticket_id": "ticket-1", "status": "lost"},
        },
    ),
    "add_comment": (
        [{"ticket_id": "ticket-1", "body": "We send a new lamp."}],
        {
            "ticket_not_found": {"ticket_id": "ticket-9", "body": "Hello"},
            "invalid_comment": {"ticket_id": "ticket-1", "body": " "},
        },
    ),
    "close_ticket": ([{"ticket_id": "ticket-1"}, {"ticket_id": "ticket-2"}], _NO_TICKET),
    "query": ([{"table": "users", "where": {"id": "u-1"}}], {"table_not_found": {"table": "nothing"}}),
    "insert_row": (
        [_row(), _row(row_id="u-4")],
        {"table_not_found": _row("nothing"), "duplicate_row": _row(row_id="u-1"), "invalid_row": _row(row_id=" ")},
    ),
    "update_row": (
        [_update(status="old"), _update(row_id="u-2", status="old")],
        {"table_not_found": _update("nothing", status="old"), "invalid_update": _update()},
    ),
    "delete_row": (
        [{"table": "users", "where": {"id": "u-1"}}, {"table": "users", "where": {"id": "u-2"}}],
        {"table_not_found": {"table": "nothing", "where": {}}},
    ),
    "search": (
        [{"query": "refund", "limit": 2}],
        {"invalid_query": {"query": " "}, "invalid_limit": {"query": "refund", "limit": 0}},
    ),
    "list_events": ([{"calendar_id": "work"}], {}),
    "create_event": (
        [_meeting("Plan"), _meeting("Review")],
        {"invalid_event": _meeting(" "), "invalid_time": _meeting("Plan", end="2029")},
    ),
    "move_event": (
        [_move("event-1"), _move("event-1", "2030-03-01T08:00:00Z"), _move("event-2")],
        {
            "event_not_found": _move("event-9"),
            "invalid_event": _move("event-1", " "),
            "invalid_time": _move("event-1", "2031"),
        },
    ),
    "cancel_event": ([{"event_id": "event-1"}, {"event_id": "event-2"}], {"event_not_found": {"event_id": "event-9"}}),
    "read_file": (
        [{"path": "a.txt"}],
        {"file_not_found": {"path": "c.txt"}, "invalid_path": {"path": "../a.txt"}},
    ),
    "write_file": (
        [{"path": "c.txt", "content": "three"}, {"path": "d.txt", "content": "four"}],
        {"invalid_path": {"path": "../c.txt", "content": "three"}},
    ),
    "list_files": ([{"prefix": "a"}], {}),
    "delete_file": (
        [{"path": "a.txt"}, {"path": "b.txt"}],
        {"file_not_found": {"path": "c.txt"}, "invalid_path": {"path": "../a.txt"}},
    ),
}
