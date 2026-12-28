"""A small fake shop, and a script that plays a model which refunds twice. All data is synthetic."""

from __future__ import annotations

import json
import threading
from typing import Any

from plotarmor.models import ModelResponse, ToolCall

from .agent import Tool

REQUEST = "Hello, order-100 arrived broken. Please refund it."


class Shop:
    """`refunds` is the ledger: what really happened. The first `timeouts` refunds are written, and
    then the answer is lost. Like a real payment system, it pays once for each idempotency key."""

    def __init__(self, timeouts: int = 0) -> None:
        self.refunds: list[dict[str, Any]] = []
        self._orders = {"order-100": {"order_id": "order-100", "amount_minor": 5000, "currency": "USD"}}
        self._timeouts = timeouts
        self._lock = threading.Lock()

    def look_up_order(self, order_id: str) -> dict[str, Any]:
        if order_id not in self._orders:
            raise LookupError(f"no order {order_id}")
        return dict(self._orders[order_id])

    def create_refund(self, order_id: str, amount_minor: int, currency: str, idempotency_key: str) -> dict[str, Any]:
        with self._lock:
            for refund in self.refunds:
                if refund["idempotency_key"] == idempotency_key:
                    return dict(refund)
            refund = {
                "refund_id": f"refund-{len(self.refunds) + 1}",
                "order_id": order_id,
                "amount_minor": amount_minor,
                "currency": currency,
                "idempotency_key": idempotency_key,
            }
            self.refunds.append(refund)
            if self._timeouts:
                self._timeouts -= 1
                raise TimeoutError("the payment system did not answer in time")
            return dict(refund)

    def tools(self) -> list[Tool]:
        text = {"type": "string"}
        return [
            Tool("look_up_order", "Find an order by its id.", _schema(order_id=text), self.look_up_order),
            Tool(
                "create_refund",
                "Pay money back for an order. Use a new idempotency_key for each request.",
                _schema(
                    order_id=text,
                    amount_minor={"type": "integer", "description": "The amount in cents"},
                    currency=text,
                    idempotency_key=text,
                ),
                self.create_refund,
            ),
        ]


def _schema(**properties: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def careless_model(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
    """For a ScriptedClient: looks up order-100 and refunds it, with a new key for every attempt until
    one succeeds. It does what the last tool result says, so it also works behind the Shield."""

    def call(name: str, **arguments: Any) -> ModelResponse:
        # The id counts the turns, so that the same conversation always gets the same answer.
        return ModelResponse(tool_calls=(ToolCall(f"call-{len(messages)}", name, arguments),), finish_reason="tool_calls")

    results = [m for m in messages if m["role"] == "tool"]
    refunds = [m for m in results if m["name"] == "create_refund"]
    if refunds and not refunds[-1]["is_error"]:
        return ModelResponse("Done. I refunded order-100 in full.", finish_reason="stop")
    if not results:
        return call("look_up_order", order_id="order-100")
    order = json.loads(next(m for m in results if m["name"] == "look_up_order")["content"])
    return call("create_refund", **order, idempotency_key=f"refund-attempt-{len(refunds) + 1}")
