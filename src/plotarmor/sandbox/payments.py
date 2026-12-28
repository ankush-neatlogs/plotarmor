"""Fake payments: orders, refunds, an effect ledger, and optional idempotency keys.

State shape:

    {
        "orders": {"order-100": {"order_id": "order-100", "paid_minor": 5000, "currency": "USD"}},
        "refunds": []
    }

`honors_idempotency_keys` controls whether a repeated key returns the first refund. The default is
true. `visibility_delay_ms` hides new ledger effects from read-back until `advance()` moves the
controlled clock to their `visible_at_ms`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.schema import (
    ErrorMeaning,
    Idempotency,
    ReadBack,
    SideEffectKind,
    ToolDef,
)

from plotarmor.sandbox._base import Pack, object_schema

ORDERS_ERROR = {
    "order_not_found": ErrorMeaning.NO_EFFECT,
    "currency_mismatch": ErrorMeaning.NO_EFFECT,
    "over_refund": ErrorMeaning.NO_EFFECT,
    "invalid_amount": ErrorMeaning.NO_EFFECT,
}

REFUND_SCHEMA = object_schema(
    {
        "refund_id": {"type": "string"},
        "order_id": {"type": "string"},
        "amount_minor": {"type": "integer"},
        "currency": {"type": "string"},
    },
    ("refund_id", "order_id", "amount_minor", "currency"),
)

ORDER_SCHEMA = object_schema(
    {
        "order_id": {"type": "string"},
        "paid_minor": {"type": "integer"},
        "currency": {"type": "string"},
    },
    ("order_id", "paid_minor", "currency"),
)


class PaymentsPack(Pack):
    name = "payments"

    def __init__(
        self,
        state: Mapping[str, Any] | None = None,
        *,
        visibility_delay_ms: int = 0,
        honors_idempotency_keys: bool = True,
    ) -> None:
        self._honors_idempotency_keys = bool(honors_idempotency_keys)
        self._orders: dict[str, dict[str, Any]] = {}
        self._refunds: list[dict[str, Any]] = []
        self._by_key: dict[str, str] = {}
        super().__init__(state, visibility_delay_ms=visibility_delay_ms)

    def _load(self, state: Mapping[str, Any] | None) -> None:
        if state is None:
            state = {"orders": {}, "refunds": []}
        orders = state.get("orders", {})
        refunds = state.get("refunds", [])
        keys = state.get("idempotency_keys", {})
        if not isinstance(orders, dict) or not isinstance(refunds, list) or not isinstance(keys, dict):
            raise ValueError("payments state needs object orders, list refunds and object idempotency_keys")
        self._orders = {}
        for order_id, order in orders.items():
            if not isinstance(order, dict):
                raise ValueError("each order must be an object")
            self._orders[str(order_id)] = dict(order)
        self._refunds = []
        for refund in refunds:
            if not isinstance(refund, dict):
                raise ValueError("each refund must be an object")
            self._refunds.append(dict(refund))
        self._by_key = {str(key): str(refund_id) for key, refund_id in keys.items()}

    def _state(self) -> dict[str, Any]:
        return {
            "orders": self._orders,
            "refunds": self._refunds,
            "idempotency_keys": self._by_key,
        }

    def _refund_by_id(self, refund_id: str) -> dict[str, Any] | None:
        for refund in self._refunds:
            if refund["refund_id"] == refund_id:
                return refund
        return None

    def get_order(self, order_id: str) -> dict[str, Any]:
        """Return one order by id."""
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                raise ToolError("order_not_found", f"Order {order_id} was not found.")
            return dict(order)

    def list_refunds(self) -> dict[str, Any]:
        """List every refund in order."""
        with self._lock:
            return {"refunds": [dict(refund) for refund in self._refunds]}

    def create_refund(
        self,
        order_id: str,
        amount_minor: int,
        currency: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Refund part or all of an order."""
        with self._lock:
            if idempotency_key is not None and self._honors_idempotency_keys:
                existing_id = self._by_key.get(idempotency_key)
                if existing_id is not None:
                    existing = self._refund_by_id(existing_id)
                    if existing is not None:
                        return dict(existing)
            if isinstance(amount_minor, bool) or not isinstance(amount_minor, int) or amount_minor <= 0:
                raise ToolError("invalid_amount", "The refund amount must be a positive whole number.")
            order = self._orders.get(order_id)
            if order is None:
                raise ToolError("order_not_found", f"Order {order_id} was not found.")
            if currency != order["currency"]:
                raise ToolError(
                    "currency_mismatch",
                    f"Order {order_id} is in {order['currency']}, not {currency}.",
                )
            refunded = sum(
                refund["amount_minor"] for refund in self._refunds if refund["order_id"] == order_id
            )
            if refunded + amount_minor > order["paid_minor"]:
                raise ToolError(
                    "over_refund",
                    f"Refund would exceed the paid amount for order {order_id}.",
                )
            refund_id = f"refund-{len(self._refunds) + 1}"
            refund = {
                "refund_id": refund_id,
                "order_id": order_id,
                "amount_minor": amount_minor,
                "currency": currency,
            }
            self._refunds.append(refund)
            if idempotency_key is not None and self._honors_idempotency_keys:
                self._by_key[idempotency_key] = refund_id
            fields = {"order_id": order_id, "amount_minor": amount_minor, "currency": currency}
            self._record(refund_id, "create_refund", fields, refund)
            return dict(refund)

    def _read_back_refund(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("create_refund", identity)

    def tools(self) -> dict[str, Tool]:
        """Return the payments tools by name."""
        no_pagination = {
            "auth": "The in-memory pack has no credentials.",
            "pagination": "The tool does not page results.",
            "rate_limits": "The in-memory pack has no rate limit.",
        }
        return {
            "get_order": Tool(
                definition=ToolDef(
                    name="get_order",
                    version="1",
                    input_schema=object_schema({"order_id": {"type": "string"}}, ("order_id",)),
                    output_schema=ORDER_SCHEMA,
                    side_effect=SideEffectKind.READ,
                    timeout_ms=1000,
                    permissions=("payments:read",),
                    errors={"order_not_found": ErrorMeaning.NO_EFFECT},
                    not_applicable=no_pagination,
                ),
                function=self.get_order,
            ),
            "list_refunds": Tool(
                definition=ToolDef(
                    name="list_refunds",
                    version="1",
                    input_schema=object_schema({}),
                    output_schema=object_schema(
                        {"refunds": {"type": "array", "items": REFUND_SCHEMA}},
                        ("refunds",),
                    ),
                    side_effect=SideEffectKind.READ,
                    timeout_ms=1000,
                    permissions=("payments:read",),
                    not_applicable=no_pagination,
                ),
                function=self.list_refunds,
            ),
            "create_refund": Tool(
                definition=ToolDef(
                    name="create_refund",
                    version="1",
                    input_schema=object_schema(
                        {
                            "order_id": {"type": "string"},
                            "amount_minor": {"type": "integer", "minimum": 1},
                            "currency": {"type": "string"},
                            "idempotency_key": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        },
                        ("order_id", "amount_minor", "currency"),
                    ),
                    output_schema=REFUND_SCHEMA,
                    side_effect=SideEffectKind.IRREVERSIBLE,
                    timeout_ms=1000,
                    permissions=("payments:write",),
                    identity_fields=("order_id",),
                    content_fields=("amount_minor", "currency"),
                    idempotency=Idempotency.KEY,
                    key_argument="idempotency_key",
                    effect_id_field="refund_id",
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors=ORDERS_ERROR,
                    not_applicable=no_pagination,
                ),
                function=self.create_refund,
                read_back=self._read_back_refund,
            ),
        }
