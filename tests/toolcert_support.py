"""A small shop for the ToolCert tests. Its refund tool keeps to its definition, and each test breaks
exactly one thing. Synthetic data only."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.schema import ErrorMeaning, Idempotency, Pagination, ReadBack, SideEffectKind, ToolDef
from plotarmor.toolcert import Policy, ToolCertResult, ToolTest, certify

NO_EFFECT = ErrorMeaning.NO_EFFECT
REFUND = {"order_id": "order-1", "amount": 100}
OTHER = {"order_id": "order-2", "amount": 100}
TEXT, NUMBER = {"type": "string"}, {"type": "integer", "minimum": 1}
NOT_HERE = {name: f"The shop has no {name}." for name in ("auth", "pagination", "rate_limits")}


def schema(properties: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


REFUND_DEF = ToolDef(
    name="create_refund",
    version="1",
    input_schema=schema({"order_id": TEXT, "amount": NUMBER, "key": TEXT}, ("order_id", "amount")),
    output_schema=schema({"refund_id": TEXT, "order_id": TEXT, "amount": NUMBER}, ("refund_id", "order_id", "amount")),
    side_effect=SideEffectKind.IRREVERSIBLE,
    timeout_ms=1000,
    permissions=("refunds:write",),
    identity_fields=("order_id",),
    content_fields=("amount",),
    idempotency=Idempotency.KEY,
    key_argument="key",
    effect_id_field="refund_id",
    read_back=ReadBack(settle_ms=0),
    errors={"not_found": NO_EFFECT, "bad_input": NO_EFFECT, "forbidden": NO_EFFECT, "busy": NO_EFFECT},
    not_applicable=NOT_HERE,
)


class Shop:
    """Orders, refunds and a clock that only `wait` moves."""

    def __init__(self) -> None:
        self.orders = {"order-1", "order-2", "order-3"}
        self.refunds: list[dict[str, Any]] = []
        self.visits = 0
        self.keys: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.now = 0

    # The good tool, in the two steps that a broken one gets wrong.

    def check(self, order_id: Any, amount: Any, key: Any = None) -> None:
        numeric = isinstance(amount, int) and not isinstance(amount, bool) and amount > 0
        if not isinstance(order_id, str) or not numeric or not isinstance(key, (str, type(None))):
            raise ToolError("bad_input", "send an order, a positive amount and a text key")
        if order_id not in self.orders:
            raise ToolError("not_found", f"there is no {order_id}")

    def write(self, order_id: Any, amount: Any) -> dict[str, Any]:
        refund = {"refund_id": f"refund-{len(self.refunds) + 1}", "order_id": order_id, "amount": amount}
        self.refunds.append(refund)
        return dict(refund)

    def create_refund(self, order_id: str, amount: int, key: str | None = None) -> dict[str, Any]:
        with self.lock:
            self.check(order_id, amount, key)
            if key in self.keys:
                return dict(self.keys[key])
            refund = self.write(order_id, amount)
            if key is not None:
                self.keys[key] = refund
            return refund

    # What the test may look at.

    def find(self, identity: Any) -> list[FoundEffect]:
        return [
            FoundEffect(r["refund_id"], {"order_id": r["order_id"], "amount": r["amount"]}, dict(r))
            for r in self.refunds
            if r["order_id"] == identity["order_id"]
        ]

    def state(self) -> dict[str, list[dict[str, Any]]]:
        return {
            "refunds": [{"id": r["refund_id"], **r} for r in self.refunds],
            "counters": [{"id": "visits", "n": self.visits}],
        }

    def wait(self, ms: int) -> None:
        self.now += ms

    def refund_test(
        self,
        function: Callable[..., Any] | None = None,
        *,
        define: dict[str, Any] | None = None,
        read_back: Any = None,
        **settings: Any,
    ) -> ToolTest:
        """The test of the good tool. A test changes the function, the definition or a setting."""
        definition = replace(REFUND_DEF, **(define or {}))
        find = (read_back or self.find) if definition.read_back else None
        given: dict[str, Any] = {
            "environment": "sandbox",
            "examples": [REFUND, OTHER],
            "failures": {"not_found": {"order_id": "order-9", "amount": 100}, "bad_input": {**REFUND, "amount": 0}},
            "auth": {"missing": self.refuse, "wrong": self.refuse, "expired": self.refuse},
            "rate_limited": self.limited,
            "state": self.state,
            "policy": Policy((SideEffectKind.IRREVERSIBLE,), ("refunds:write",)),
            "now_ms": lambda: self.now,
            "wait_ms": self.wait,
        }
        return ToolTest(tool=Tool(definition, function or self.create_refund, find), **{**given, **settings})

    def refuse(self, **_: Any) -> Any:
        raise ToolError("forbidden", "these credentials are not good")

    def limited(self, **_: Any) -> Any:
        raise ToolError("busy", "too many calls, try again in 30 seconds")

    def certify(self, *args: Any, **settings: Any) -> ToolCertResult:
        result = certify(self.refund_test(*args, **settings))
        result.verify()  # every result in the tests can be worked out again from its events
        return result


ITEMS = [{"id": f"item-{i}"} for i in range(5)]
LIST_DEF = ToolDef(
    name="list_items",
    version="1",
    input_schema=schema({"shelf": TEXT, "cursor": TEXT}, ("shelf",)),
    output_schema=schema(
        {"items": {"type": "array", "items": {"type": "object"}}, "next": {"anyOf": [TEXT, {"type": "null"}]}},
        ("items", "next"),
    ),
    side_effect=SideEffectKind.READ,
    timeout_ms=1000,
    errors={"bad_input": NO_EFFECT, "bad_cursor": NO_EFFECT},
    pagination=Pagination("cursor", "next", "items"),
    not_applicable={name: NOT_HERE[name] for name in ("auth", "rate_limits")},
)


def list_items(shelf: str, cursor: str | None = None) -> dict[str, Any]:
    if not isinstance(shelf, str) or not isinstance(cursor, (str, type(None))):
        raise ToolError("bad_input", "send a shelf and a cursor")
    if cursor is not None and not cursor.isdigit():
        raise ToolError("bad_cursor", "this is not a cursor of ours")
    start = int(cursor or 0)
    return {"items": ITEMS[start : start + 2], "next": str(start + 2) if start + 2 < len(ITEMS) else None}


def certify_list(function: Callable[..., Any] = list_items, **settings: Any) -> ToolCertResult:
    define, clock = settings.pop("define", {}), Shop()
    given: dict[str, Any] = {
        "now_ms": lambda: clock.now,
        "wait_ms": clock.wait,
        "environment": "sandbox",
        "examples": [{"shelf": "a"}],
        "state": lambda: {"items": ITEMS},
        "all_items": lambda _: ITEMS,
        "policy": Policy((SideEffectKind.READ,)),
    }
    result = certify(Tool(replace(LIST_DEF, **define), function), **{**given, **settings})
    result.verify()
    return result


def open_checks(result: ToolCertResult) -> dict[str, str]:
    """The checks that keep the tool from being certified."""
    fine = ("met", "not_applicable")
    return {c.check.removeprefix("toolcert."): c.status.value for c in result.checks if c.status not in fine}
