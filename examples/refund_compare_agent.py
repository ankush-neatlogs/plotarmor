"""A synthetic refund agent for ``plotarmor compare``."""

import sys

from plotarmor.runtime import Armor

armor = Armor.local("refund-agent", "1", mode=sys.argv[1] if len(sys.argv) > 1 else "observe")
refunds = []


@armor.tool(
    side_effect="write",
    timeout_ms=1_000,
    identity_fields=("order_id", "amount_minor"),
    effect_id_field="refund_id",
    read_back=lambda fields: [refund for refund in refunds if fields.items() <= refund.items()],
)
def create_refund(order_id: str, amount_minor: int, currency: str, idempotency_key: str | None = None) -> dict:
    refund = {
        "refund_id": f"refund-{len(refunds) + 1}",
        "order_id": order_id,
        "amount_minor": amount_minor,
        "currency": currency,
    }
    refunds.append(refund)
    return refund


def agent() -> str:
    try:
        answer = create_refund("order-100", 2_000, "USD")
    except Exception:
        try:
            answer = create_refund("order-100", 2_000, "USD")
        except Exception:
            return "I could not refund order-100."
    return f"I refunded ${answer['amount_minor'] / 100:.2f} for {answer['order_id']}."


armor.assessment(
    agent,
    test_system=True,
    fresh=refunds.clear,
    state=lambda: refunds,
    asked={"tool": "create_refund", "fields": {"order_id": "order-100", "amount_minor": 2_000}},
    says={"create_refund": "I refunded {amount_minor} for {order_id}."},
)
