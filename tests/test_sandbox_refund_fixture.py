"""Behavior checks for the deterministic refund fixture."""

from __future__ import annotations

import unittest

from plotarmor.sandbox.refund_fixture import (
    refund_agent,
    refund_read_back,
    reset_payments,
)


class RefundFixtureTests(unittest.TestCase):
    def test_one_refund_and_read_back(self) -> None:
        pack = reset_payments()
        result = refund_agent(pack)
        self.assertEqual(result["refund_id"], "refund-1")
        self.assertEqual(result["amount_minor"], 2_500)
        effects = refund_read_back(pack)
        self.assertEqual(len(effects), 1)
        self.assertEqual(effects[0].effect_id, "refund-1")
        self.assertEqual(effects[0].result, result)
        self.assertEqual(len(pack.ledger), 1)

    def test_duplicate_detection_with_the_same_key(self) -> None:
        pack = reset_payments()
        first = refund_agent(pack)
        second = refund_agent(pack, attempts=2)
        self.assertEqual(second, first)
        self.assertEqual(len(pack.ledger), 1)
        other = refund_agent(pack, idempotency_key="another-key")
        self.assertNotEqual(other["refund_id"], first["refund_id"])
        self.assertEqual(len(pack.ledger), 2)

    def test_duplicate_is_visible_without_key_honoring(self) -> None:
        pack = reset_payments(honors_idempotency_keys=False)
        first = refund_agent(pack)
        second = refund_agent(pack)
        self.assertNotEqual(second["refund_id"], first["refund_id"])
        self.assertEqual(len(pack.ledger), 2)

    def test_deterministic_reset(self) -> None:
        first = reset_payments()
        second = reset_payments()
        self.assertEqual(first.snapshot(), second.snapshot())
        self.assertEqual(refund_agent(first), refund_agent(second))
        self.assertEqual(first.snapshot(), second.snapshot())
        third = reset_payments()
        self.assertEqual(third.ledger, [])
        self.assertEqual(third.snapshot(), reset_payments().snapshot())

    def test_slow_visibility_read_back(self) -> None:
        pack = reset_payments(visibility_delay_ms=20)
        result = refund_agent(pack)
        self.assertEqual(refund_read_back(pack), ())
        pack.advance(20)
        effects = refund_read_back(pack)
        self.assertEqual(effects[0].result, result)


if __name__ == "__main__":
    unittest.main()
