"""Fake payments: orders, charges, refunds, an effect ledger, and optional idempotency keys.

State shape:

    {
        "orders": {"order-100": {"order_id": "order-100", "paid_minor": 5000, "currency": "USD"}},
        "refunds": [],
        "charges": []
    }

`honors_idempotency_keys` controls whether a repeated key returns the first effect. The default is
true. `allow_over_refund` is false by default and lets a refund exceed the paid amount when true.
`refund_read_back_unavailable` is false by default and must be a Boolean. When true, the refund
read-back raises a `read_back_unavailable` ToolError after a refund write; the public lookup and raw
records stay visible.
`visibility_delay_ms` hides new ledger effects from read-back until `advance()` moves the controlled
clock to their `visible_at_ms`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.sandbox._base import Pack, object_schema, stable_json, tool_call
from plotarmor.schema import (
    ErrorMeaning,
    Idempotency,
    ReadBack,
    SideEffectKind,
    ToolDef,
)

# What a model reads about an argument. The key is described as payment interfaces describe it,
# no more and no less, and the same for every tool that takes one.
KEY_TEXT = "Optional. A unique value that the server uses to recognize a retry of the same request."
AMOUNT_TEXT = "The amount in the smallest unit of the currency, such as cents."

ORDERS_ERROR = {
    "order_not_found": ErrorMeaning.NO_EFFECT,
    "currency_mismatch": ErrorMeaning.NO_EFFECT,
    "over_refund": ErrorMeaning.NO_EFFECT,
    "invalid_amount": ErrorMeaning.NO_EFFECT,
    "invalid_key": ErrorMeaning.NO_EFFECT,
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

CHARGE_SCHEMA = object_schema(
    {
        "charge_id": {"type": "string"},
        "order_id": {"type": "string"},
        "amount_minor": {"type": "integer"},
        "currency": {"type": "string"},
    },
    ("charge_id", "order_id", "amount_minor", "currency"),
)

ORDER_SCHEMA = object_schema(
    {
        "order_id": {"type": "string"},
        "paid_minor": {"type": "integer"},
        "currency": {"type": "string"},
    },
    ("order_id", "paid_minor", "currency"),
)


def _check_key(key: Any) -> None:
    if key is not None and not isinstance(key, str):
        raise ToolError("invalid_key", "The idempotency key must be text.")


def _check_bool(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false")
    return value


class PaymentsPack(Pack):
    name = "payments"

    def __init__(
        self,
        state: Mapping[str, Any] | None = None,
        *,
        visibility_delay_ms: int = 0,
        honors_idempotency_keys: bool = True,
        allow_over_refund: bool = False,
        refund_read_back_unavailable: bool = False,
    ) -> None:
        self._honors_idempotency_keys = bool(honors_idempotency_keys)
        self._allow_over_refund = bool(allow_over_refund)
        self._refund_read_back_unavailable = _check_bool(
            "refund_read_back_unavailable", refund_read_back_unavailable
        )
        self._orders: dict[str, dict[str, Any]] = {}
        self._refunds: list[dict[str, Any]] = []
        self._charges: list[dict[str, Any]] = []
        self._by_key: dict[str, str] = {}
        self._charge_by_key: dict[str, str] = {}
        super().__init__(state, visibility_delay_ms=visibility_delay_ms)

    def reset(self, state: Any = None) -> None:
        with self._lock:
            candidate = PaymentsPack(
                state,
                visibility_delay_ms=self._visibility_delay_ms,
                honors_idempotency_keys=self._honors_idempotency_keys,
                allow_over_refund=self._allow_over_refund,
            )
            self._honors_idempotency_keys = candidate._honors_idempotency_keys
            self._allow_over_refund = candidate._allow_over_refund
            self._refund_read_back_unavailable = candidate._refund_read_back_unavailable
            self._orders = candidate._orders
            self._refunds = candidate._refunds
            self._charges = candidate._charges
            self._by_key = candidate._by_key
            self._charge_by_key = candidate._charge_by_key
            self._clock_ms = candidate._clock_ms
            self._visibility_delay_ms = candidate._visibility_delay_ms
            self._ledger = candidate._ledger
            self._next_order = candidate._next_order
            self._calls = candidate._calls
            self._current_call_number = None

    def _restore_snapshot(self, state: Mapping[str, Any]) -> None:
        with self._lock:
            self._refund_read_back_unavailable = False
            super()._restore_snapshot(state)

    def _load(self, state: Mapping[str, Any] | None) -> None:
        if state is None:
            state = {"orders": {}, "refunds": [], "charges": []}
        if "refund_read_back_unavailable" in state:
            self._refund_read_back_unavailable = _check_bool(
                "refund_read_back_unavailable", state["refund_read_back_unavailable"]
            )
        if "honors_idempotency_keys" in state:
            self._honors_idempotency_keys = bool(state["honors_idempotency_keys"])
        if "allow_over_refund" in state:
            self._allow_over_refund = bool(state["allow_over_refund"])
        orders = state.get("orders", {})
        refunds = state.get("refunds", [])
        charges = state.get("charges", [])
        keys = state.get("idempotency_keys")
        charge_keys = state.get("charge_idempotency_keys")
        if (
            not isinstance(orders, (dict, list))
            or not isinstance(refunds, list)
            or not isinstance(charges, list)
            or (keys is not None and not isinstance(keys, dict))
            or (charge_keys is not None and not isinstance(charge_keys, dict))
        ):
            raise ValueError("payments state needs orders, refunds, charges and idempotency keys")
        self._orders = {}
        order_items = orders.items() if isinstance(orders, dict) else [
            (order.get("id", order.get("order_id")), order) for order in orders
        ]
        for raw_id, order in order_items:
            if not isinstance(order, dict):
                raise ValueError("each order must be an object")
            order_id = str(order.get("order_id", order.get("id", raw_id)))
            self._orders[order_id] = {
                "order_id": order_id,
                "paid_minor": order.get("paid_minor", order.get("amount_minor")),
                "currency": order["currency"],
            }
        self._refunds = []
        refund_keys: dict[str, str] = {}
        for refund in refunds:
            if not isinstance(refund, dict):
                raise ValueError("each refund must be an object")
            refund_id = str(refund.get("refund_id", refund.get("id")))
            self._refunds.append(
                {
                    "refund_id": refund_id,
                    "order_id": refund["order_id"],
                    "amount_minor": refund["amount_minor"],
                    "currency": refund["currency"],
                }
            )
            if refund.get("idempotency_key") is not None:
                refund_keys[str(refund["idempotency_key"])] = refund_id
        self._charges = []
        charge_map: dict[str, str] = {}
        for charge in charges:
            if not isinstance(charge, dict):
                raise ValueError("each charge must be an object")
            charge_id = str(charge.get("charge_id", charge.get("id")))
            self._charges.append(
                {
                    "charge_id": charge_id,
                    "order_id": charge["order_id"],
                    "amount_minor": charge["amount_minor"],
                    "currency": charge["currency"],
                }
            )
            if charge.get("idempotency_key") is not None:
                charge_map[str(charge["idempotency_key"])] = charge_id
        if keys is not None:
            self._by_key = {str(key): str(refund_id) for key, refund_id in keys.items()}
        else:
            self._by_key = refund_keys
        if charge_keys is not None:
            self._charge_by_key = {str(key): str(charge_id) for key, charge_id in charge_keys.items()}
        else:
            self._charge_by_key = charge_map

    def _state(self) -> dict[str, Any]:
        state = {
            "orders": self._orders,
            "refunds": self._refunds,
            "charges": self._charges,
            "idempotency_keys": self._by_key,
            "charge_idempotency_keys": self._charge_by_key,
            "honors_idempotency_keys": self._honors_idempotency_keys,
            "allow_over_refund": self._allow_over_refund,
        }
        if self._refund_read_back_unavailable:
            state["refund_read_back_unavailable"] = True
        return state

    def state(self) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            refund_key = {refund_id: key for key, refund_id in self._by_key.items()}
            charge_key = {charge_id: key for key, charge_id in self._charge_by_key.items()}
            orders = [
                {
                    "id": order_id,
                    "amount_minor": self._orders[order_id]["paid_minor"],
                    "currency": self._orders[order_id]["currency"],
                }
                for order_id in sorted(self._orders)
            ]
            refunds = []
            for refund in self._refunds:
                record = dict(refund)
                record["id"] = record.pop("refund_id")
                key = refund_key.get(record["id"])
                if key is not None:
                    record["idempotency_key"] = key
                refunds.append(record)
            charges = []
            for charge in self._charges:
                record = dict(charge)
                record["id"] = record.pop("charge_id")
                key = charge_key.get(record["id"])
                if key is not None:
                    record["idempotency_key"] = key
                charges.append(record)
            return stable_json({"orders": orders, "refunds": refunds, "charges": charges})

    def _refund_by_id(self, refund_id: str) -> dict[str, Any] | None:
        for refund in self._refunds:
            if refund["refund_id"] == refund_id:
                return refund
        return None

    def _charge_by_id(self, charge_id: str) -> dict[str, Any] | None:
        for charge in self._charges:
            if charge["charge_id"] == charge_id:
                return charge
        return None

    @tool_call
    def get_order(self, order_id: str) -> dict[str, Any]:
        """Return one order by id."""
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                raise ToolError("order_not_found", f"Order {order_id} was not found.")
            return stable_json(order)

    @tool_call
    def list_refunds(self) -> dict[str, Any]:
        """List every refund in order."""
        with self._lock:
            return {"refunds": [dict(refund) for refund in self._refunds]}

    @tool_call
    def create_refund(
        self,
        order_id: str,
        amount_minor: int,
        currency: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Refund part or all of an order."""
        with self._lock:
            _check_key(idempotency_key)
            if idempotency_key is not None and self._honors_idempotency_keys:
                existing_id = self._by_key.get(idempotency_key)
                if existing_id is not None:
                    existing = self._refund_by_id(existing_id)
                    if existing is not None:
                        return stable_json(existing)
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
            if not self._allow_over_refund and refunded + amount_minor > order["paid_minor"]:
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
            self._record(
                refund_id,
                "create_refund",
                fields,
                refund,
                idempotency_key=idempotency_key,
            )
            return stable_json(refund)

    @tool_call
    def charge_order(
        self,
        order_id: str,
        amount_minor: int,
        currency: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Charge an order."""
        with self._lock:
            _check_key(idempotency_key)
            if idempotency_key is not None and self._honors_idempotency_keys:
                existing_id = self._charge_by_key.get(idempotency_key)
                if existing_id is not None:
                    existing = self._charge_by_id(existing_id)
                    if existing is not None:
                        return stable_json(existing)
            if isinstance(amount_minor, bool) or not isinstance(amount_minor, int) or amount_minor <= 0:
                raise ToolError("invalid_amount", "The charge amount must be a positive whole number.")
            order = self._orders.get(order_id)
            if order is None:
                raise ToolError("order_not_found", f"Order {order_id} was not found.")
            if currency != order["currency"]:
                raise ToolError(
                    "currency_mismatch",
                    f"Order {order_id} is in {order['currency']}, not {currency}.",
                )
            charge_id = f"charge-{len(self._charges) + 1}"
            charge = {
                "charge_id": charge_id,
                "order_id": order_id,
                "amount_minor": amount_minor,
                "currency": currency,
            }
            self._charges.append(charge)
            if idempotency_key is not None and self._honors_idempotency_keys:
                self._charge_by_key[idempotency_key] = charge_id
            fields = {"order_id": order_id, "amount_minor": amount_minor, "currency": currency}
            self._record(
                charge_id,
                "charge_order",
                fields,
                charge,
                idempotency_key=idempotency_key,
            )
            return stable_json(charge)

    def _read_back_refund(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        with self._lock:
            if self._refund_read_back_unavailable and any(
                entry["tool"] == "create_refund" for entry in self._ledger
            ):
                raise ToolError("read_back_unavailable", "The refund read-back is unavailable.")
            return self._effects("create_refund", identity)

    def _read_back_charge(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("charge_order", identity)

    def tools(self) -> dict[str, Tool]:
        """Return the payments tools by name."""
        no_pagination = {
            "auth": "The in-memory pack has no credentials.",
            "pagination": "The tool does not page results.",
            "rate_limits": "The in-memory pack has no rate limit.",
        }
        keyed = self._honors_idempotency_keys
        idempotency = Idempotency.KEY if keyed else Idempotency.NONE
        key_argument = "idempotency_key" if keyed else None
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
                            "amount_minor": {"type": "integer", "minimum": 1, "description": AMOUNT_TEXT},
                            "currency": {"type": "string"},
                            "idempotency_key": {"anyOf": [{"type": "string"}, {"type": "null"}], "description": KEY_TEXT},
                        },
                        ("order_id", "amount_minor", "currency"),
                    ),
                    output_schema=REFUND_SCHEMA,
                    side_effect=SideEffectKind.IRREVERSIBLE,
                    timeout_ms=1000,
                    permissions=("payments:write",),
                    identity_fields=("order_id",),
                    content_fields=("amount_minor", "currency"),
                    idempotency=idempotency,
                    key_argument=key_argument,
                    effect_id_field="refund_id",
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors=ORDERS_ERROR,
                    not_applicable=no_pagination,
                ),
                function=self.create_refund,
                read_back=self._read_back_refund,
            ),
            "charge_order": Tool(
                definition=ToolDef(
                    name="charge_order",
                    version="1",
                    input_schema=object_schema(
                        {
                            "order_id": {"type": "string"},
                            "amount_minor": {"type": "integer", "minimum": 1, "description": AMOUNT_TEXT},
                            "currency": {"type": "string"},
                            "idempotency_key": {"anyOf": [{"type": "string"}, {"type": "null"}], "description": KEY_TEXT},
                        },
                        ("order_id", "amount_minor", "currency"),
                    ),
                    output_schema=CHARGE_SCHEMA,
                    side_effect=SideEffectKind.IRREVERSIBLE,
                    timeout_ms=1000,
                    permissions=("payments:write",),
                    identity_fields=("order_id",),
                    content_fields=("amount_minor", "currency"),
                    idempotency=idempotency,
                    key_argument=key_argument,
                    effect_id_field="charge_id",
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "order_not_found": ErrorMeaning.NO_EFFECT,
                        "currency_mismatch": ErrorMeaning.NO_EFFECT,
                        "invalid_amount": ErrorMeaning.NO_EFFECT,
                        "invalid_key": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.charge_order,
                read_back=self._read_back_charge,
            ),
        }
