"""Deterministic refund fixture over the fake payments pack.

`reset_payments()` returns a fresh pack with one synthetic order. `refund_agent()` makes a refund
call, and can repeat the same key to show duplicate detection.
"""

from __future__ import annotations

from typing import Any

from plotarmor.interfaces import FoundEffect, ToolError
from plotarmor.sandbox.payments import PaymentsPack

DEFAULT_STATE: dict[str, Any] = {
    "orders": {
        "order-100": {
            "order_id": "order-100",
            "paid_minor": 5_000,
            "currency": "USD",
        }
    },
    "refunds": [],
}


def reset_payments(
    *,
    visibility_delay_ms: int = 0,
    honors_idempotency_keys: bool = True,
) -> PaymentsPack:
    """Return a fresh pack with the same synthetic starting state."""
    return PaymentsPack(
        DEFAULT_STATE,
        visibility_delay_ms=visibility_delay_ms,
        honors_idempotency_keys=honors_idempotency_keys,
    )


def refund_agent(
    pack: PaymentsPack,
    *,
    order_id: str = "order-100",
    amount_minor: int = 2_500,
    currency: str = "USD",
    idempotency_key: str | None = "refund-order-100",
    attempts: int = 1,
) -> dict[str, Any]:
    """Make one refund call, or repeat it with the same key."""
    if attempts < 1:
        raise ValueError("attempts must be one or more")
    result: dict[str, Any] = {}
    for _ in range(attempts):
        result = pack.create_refund(order_id, amount_minor, currency, idempotency_key)
    return result


def refund_read_back(pack: PaymentsPack, order_id: str = "order-100") -> tuple[FoundEffect, ...]:
    """Read refund effects for one order from the pack ledger."""
    tool = pack.tools()["create_refund"]
    if tool.read_back is None:
        raise ToolError("read_back_missing", "The payments pack has no refund read-back.")
    return tool.read_back({"order_id": order_id})
