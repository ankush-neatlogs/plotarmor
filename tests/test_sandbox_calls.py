"""Every tool call, including reads and errors, belongs in calls()."""

from __future__ import annotations

import unittest

from plotarmor.interfaces import ToolError
from plotarmor.sandbox.payments import PaymentsPack
from plotarmor.schema import ErrorInfo, SandboxCall

STATE = {
    "orders": {
        "order-100": {"order_id": "order-100", "paid_minor": 5_000, "currency": "USD"}
    },
    "refunds": [],
}


class CallLogTests(unittest.TestCase):
    def test_calls_log_reads_writes_and_errors_in_order(self) -> None:
        pack = PaymentsPack(STATE)
        pack.advance(25)
        order = pack.get_order("order-100")
        refund = pack.create_refund("order-100", 500, "USD", idempotency_key="k1")
        with self.assertRaises(ToolError) as missing:
            pack.tools()["get_order"].function(order_id="missing")
        with self.assertRaises(ToolError):
            pack.create_refund("order-100", 99_999, "USD")
        repeat = pack.create_refund("order-100", 500, "USD", idempotency_key="k1")
        self.assertEqual(repeat, refund)

        calls = pack.calls()
        self.assertEqual(len(calls), 5)
        for index, call in enumerate(calls, start=1):
            self.assertIsInstance(call, SandboxCall)
            self.assertEqual(call.number, index)
            self.assertEqual(call.at_ms, 25)

        self.assertEqual(calls[0].tool, "get_order")
        self.assertEqual(calls[0].arguments, {"order_id": "order-100"})
        self.assertFalse(calls[0].wrote)
        self.assertEqual(calls[0].result, order)
        self.assertIsNone(calls[0].error)

        self.assertEqual(calls[1].tool, "create_refund")
        self.assertEqual(
            calls[1].arguments,
            {
                "order_id": "order-100",
                "amount_minor": 500,
                "currency": "USD",
                "idempotency_key": "k1",
            },
        )
        self.assertTrue(calls[1].wrote)
        self.assertEqual(calls[1].result, refund)
        self.assertIsNone(calls[1].error)

        self.assertEqual(calls[2].tool, "get_order")
        self.assertEqual(calls[2].arguments, {"order_id": "missing"})
        self.assertFalse(calls[2].wrote)
        self.assertIsNone(calls[2].result)
        self.assertEqual(calls[2].error, ErrorInfo("order_not_found", str(missing.exception)))

        self.assertEqual(calls[3].tool, "create_refund")
        self.assertFalse(calls[3].wrote)
        self.assertIsNone(calls[3].result)
        self.assertIsNotNone(calls[3].error)
        assert calls[3].error is not None
        self.assertEqual(calls[3].error.code, "over_refund")

        self.assertEqual(calls[4].tool, "create_refund")
        self.assertFalse(calls[4].wrote)
        self.assertEqual(calls[4].result, refund)
        self.assertIsNone(calls[4].error)

    def test_calls_are_copies_and_survive_snapshot_restore(self) -> None:
        pack = PaymentsPack(STATE)
        pack.get_order("order-100")
        first = pack.calls()
        first[0].arguments["order_id"] = "changed"
        self.assertEqual(pack.calls()[0].arguments, {"order_id": "order-100"})
        restored = PaymentsPack(pack.snapshot())
        self.assertEqual(restored.calls(), pack.calls())
        restored.get_order("order-100")
        self.assertEqual(restored.calls()[-1].number, 2)


if __name__ == "__main__":
    unittest.main()
