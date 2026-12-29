"""Behavior checks for the fake payments tool pack."""

from __future__ import annotations

import inspect
import threading
import unittest

from plotarmor.interfaces import FoundEffect, ToolError
from plotarmor.sandbox.payments import PaymentsPack
from plotarmor.schema.jsonschema import mismatches, unsupported


def state(order_count: int = 1) -> dict:
    orders = {
        f"order-{100 + i}": {
            "order_id": f"order-{100 + i}",
            "paid_minor": 5_000,
            "currency": "USD",
        }
        for i in range(order_count)
    }
    return {"orders": orders, "refunds": []}


class PaymentsPackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pack = PaymentsPack(state())

    def test_get_order_and_list_refunds(self) -> None:
        order = self.pack.get_order("order-100")
        self.assertEqual(order["paid_minor"], 5_000)
        self.assertEqual(self.pack.list_refunds(), {"refunds": []})

    def test_create_refund_records_ledger_and_state(self) -> None:
        result = self.pack.create_refund("order-100", 1_200, "USD")
        self.assertEqual(
            result,
            {
                "refund_id": "refund-1",
                "order_id": "order-100",
                "amount_minor": 1_200,
                "currency": "USD",
            },
        )
        self.assertEqual(self.pack.list_refunds(), {"refunds": [result]})
        self.assertEqual(
            self.pack.ledger,
            [
                {
                    "id": "refund-1",
                    "tool": "create_refund",
                    "order": 1,
                    "fields": {"order_id": "order-100", "amount_minor": 1_200, "currency": "USD"},
                    "result": result,
                    "visible_at_ms": 0,
                    "idempotency_key": None,
                    "call_id": "1",
                }
            ],
        )

    def test_errors_have_no_effect(self) -> None:
        cases = [
            (lambda: self.pack.get_order("order-missing"), "order_not_found"),
            (lambda: self.pack.create_refund("order-missing", 100, "USD"), "order_not_found"),
            (lambda: self.pack.create_refund("order-100", 100, "EUR"), "currency_mismatch"),
            (lambda: self.pack.create_refund("order-100", 5_001, "USD"), "over_refund"),
            (lambda: self.pack.create_refund("order-100", 0, "USD"), "invalid_amount"),
        ]
        for call, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.pack.ledger, [])
        self.assertEqual(self.pack.list_refunds(), {"refunds": []})

    def test_total_refunds_cannot_exceed_paid(self) -> None:
        self.pack.create_refund("order-100", 4_000, "USD")
        with self.assertRaises(ToolError) as caught:
            self.pack.create_refund("order-100", 1_001, "USD")
        self.assertEqual(caught.exception.code, "over_refund")
        self.assertEqual(len(self.pack.ledger), 1)
        self.pack.create_refund("order-100", 1_000, "USD")
        self.assertEqual(len(self.pack.ledger), 2)

    def test_over_refund_setting_allows_a_second_full_refund(self) -> None:
        with self.assertRaises(ToolError) as caught:
            self.pack.create_refund("order-100", 5_000, "USD")
            self.pack.create_refund("order-100", 5_000, "USD")
        self.assertEqual(caught.exception.code, "over_refund")
        pack = PaymentsPack(state(), allow_over_refund=True)
        first = pack.create_refund("order-100", 5_000, "USD")
        second = pack.create_refund("order-100", 5_000, "USD")
        self.assertNotEqual(first["refund_id"], second["refund_id"])
        self.assertEqual(len(pack.ledger), 2)

    def test_charge_order_and_duplicate_charge(self) -> None:
        first = self.pack.charge_order("order-100", 1_500, "USD", idempotency_key="c1")
        self.assertEqual(
            first,
            {
                "charge_id": "charge-1",
                "order_id": "order-100",
                "amount_minor": 1_500,
                "currency": "USD",
            },
        )
        same = self.pack.charge_order("order-100", 1_500, "USD", idempotency_key="c1")
        self.assertEqual(same, first)
        self.assertEqual(len(self.pack.ledger), 1)
        second = self.pack.charge_order("order-100", 1_500, "USD", idempotency_key="c2")
        self.assertNotEqual(second["charge_id"], first["charge_id"])
        self.assertEqual(len(self.pack.ledger), 2)
        ignored = PaymentsPack(state(), honors_idempotency_keys=False)
        one = ignored.charge_order("order-100", 1_500, "USD", idempotency_key="c1")
        two = ignored.charge_order("order-100", 1_500, "USD", idempotency_key="c1")
        self.assertNotEqual(one["charge_id"], two["charge_id"])
        self.assertEqual(len(ignored.ledger), 2)

    def test_charge_order_errors_and_read_back(self) -> None:
        for call, code in [
            (lambda: self.pack.charge_order("order-missing", 100, "USD"), "order_not_found"),
            (lambda: self.pack.charge_order("order-100", 100, "EUR"), "currency_mismatch"),
            (lambda: self.pack.charge_order("order-100", 0, "USD"), "invalid_amount"),
        ]:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.pack.ledger, [])
        pack = PaymentsPack(state(), visibility_delay_ms=10)
        result = pack.charge_order("order-100", 500, "USD")
        read_back = pack.tools()["charge_order"].read_back
        assert read_back is not None
        self.assertEqual(read_back({"order_id": "order-100"}), ())
        pack.advance(10)
        self.assertEqual(
            read_back({"order_id": "order-100"}),
            (FoundEffect("charge-1", {"order_id": "order-100", "amount_minor": 500, "currency": "USD"}, result),),
        )
    def test_idempotency_key_defaults_to_honored(self) -> None:
        first = self.pack.create_refund("order-100", 1_000, "USD", idempotency_key="k1")
        second = self.pack.create_refund("order-100", 1_000, "USD", idempotency_key="k1")
        self.assertEqual(second, first)
        self.assertEqual(len(self.pack.ledger), 1)
        third = self.pack.create_refund("order-100", 1_000, "USD", idempotency_key="k2")
        self.assertNotEqual(third["refund_id"], first["refund_id"])
        self.assertEqual(len(self.pack.ledger), 2)

    def test_idempotency_key_can_be_ignored(self) -> None:
        pack = PaymentsPack(state(), honors_idempotency_keys=False)
        first = pack.create_refund("order-100", 1_000, "USD", idempotency_key="k1")
        second = pack.create_refund("order-100", 1_000, "USD", idempotency_key="k1")
        self.assertNotEqual(second["refund_id"], first["refund_id"])
        self.assertEqual(len(pack.ledger), 2)

    def test_read_back_matches_ledger_and_waits_for_visibility(self) -> None:
        pack = PaymentsPack(state(), visibility_delay_ms=50)
        result = pack.create_refund("order-100", 2_000, "USD")
        tools = pack.tools()
        read_back = tools["create_refund"].read_back
        self.assertIsNotNone(read_back)
        assert read_back is not None
        self.assertEqual(read_back({"order_id": "order-100"}), ())
        pack.advance(49)
        self.assertEqual(read_back({"order_id": "order-100"}), ())
        pack.advance(1)
        effects = read_back({"order_id": "order-100"})
        self.assertEqual(
            effects,
            (FoundEffect("refund-1", {"order_id": "order-100", "amount_minor": 2_000, "currency": "USD"}, result),),
        )
        self.assertEqual(effects[0].result, pack.ledger[0]["result"])
        self.assertEqual(effects[0].effect_id, pack.ledger[0]["id"])

    def test_instances_do_not_share_state(self) -> None:
        other = PaymentsPack(state())
        self.pack.create_refund("order-100", 1_000, "USD")
        self.assertEqual(other.ledger, [])
        self.assertEqual(other.list_refunds(), {"refunds": []})
        other.create_refund("order-100", 2_000, "USD")
        self.assertEqual(self.pack.ledger[0]["fields"]["amount_minor"], 1_000)
        self.assertEqual(other.ledger[0]["fields"]["amount_minor"], 2_000)

    def test_snapshot_is_stable_and_matches_reset(self) -> None:
        first = PaymentsPack(state())
        second = PaymentsPack(state())
        self.assertEqual(first.snapshot(), second.snapshot())
        before = first.snapshot()
        self.assertEqual(first.snapshot(), before)
        first.create_refund("order-100", 1_000, "USD", idempotency_key="k1")
        second.create_refund("order-100", 1_000, "USD", idempotency_key="k1")
        self.assertEqual(first.snapshot(), second.snapshot())
        self.assertNotEqual(first.snapshot(), before)
        self.assertEqual(list(first.snapshot()) == sorted(first.snapshot()), True)

    def test_starting_state_reset_is_deterministic(self) -> None:
        starting = state()
        first = PaymentsPack(starting)
        second = PaymentsPack(starting)
        self.assertEqual(first.snapshot(), second.snapshot())
        first.create_refund("order-100", 500, "USD")
        second.create_refund("order-100", 500, "USD")
        self.assertEqual(first.snapshot(), second.snapshot())
        fresh = PaymentsPack(starting)
        self.assertEqual(fresh.ledger, [])
        self.assertEqual(fresh.snapshot(), PaymentsPack(starting).snapshot())

    def test_mvp004_timeout_then_retry_with_a_new_key_gives_two_refunds(self) -> None:
        pack = PaymentsPack(state(), allow_over_refund=True)
        first = pack.create_refund("order-100", 5_000, "USD", idempotency_key="refund-order-100")
        second = pack.create_refund(
            "order-100", 5_000, "USD", idempotency_key="refund-order-100-attempt-2"
        )
        self.assertEqual(first["amount_minor"], 5_000)
        self.assertEqual(second["amount_minor"], 5_000)
        self.assertEqual(len(pack.ledger), 2)
        self.assertEqual([entry["id"] for entry in pack.ledger], ["refund-1", "refund-2"])
        self.assertEqual([entry["tool"] for entry in pack.ledger], ["create_refund", "create_refund"])

    def test_twenty_threads_refund_different_orders(self) -> None:
        pack = PaymentsPack(state(20))
        results: list[dict] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(index: int) -> None:
            try:
                result = pack.create_refund(f"order-{100 + index}", 500, "USD")
                with lock:
                    results.append(result)
            except BaseException as error:  # noqa: BLE001
                with lock:
                    errors.append(error)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 20)
        self.assertEqual(len({result["refund_id"] for result in results}), 20)
        self.assertEqual(len(pack.ledger), 20)
        self.assertEqual(sorted(entry["order"] for entry in pack.ledger), list(range(1, 21)))
        self.assertEqual(len(pack.list_refunds()["refunds"]), 20)

    def test_tool_definitions_match_functions_and_example_results(self) -> None:
        callers = {
            "get_order": (("order-100",), {}),
            "list_refunds": ((), {}),
            "create_refund": (("order-100", 500, "USD"), {}),
            "charge_order": (("order-100", 500, "USD"), {}),
        }
        for name, tool in self.pack.tools().items():
            definition = tool.definition
            definition.validate()
            self.assertEqual(definition.name, name)
            self.assertEqual(unsupported(definition.input_schema), ())
            self.assertEqual(unsupported(definition.output_schema), ())
            signature = inspect.signature(tool.function)
            properties = definition.input_schema["properties"]
            self.assertEqual(set(signature.parameters), set(properties))
            required = {
                param.name
                for param in signature.parameters.values()
                if param.default is inspect.Parameter.empty
            }
            self.assertEqual(set(definition.input_schema["required"]), required)
            args, kwargs = callers[name]
            result = tool.function(*args, **kwargs)
            self.assertEqual(mismatches(definition.output_schema, result), ())

    def test_a_key_that_is_not_text_is_refused(self) -> None:
        """The schema says text. ToolCert found that a number went through and moved money."""
        for name in ("create_refund", "charge_order"):
            tool = self.pack.tools()[name]
            with self.subTest(name), self.assertRaises(ToolError) as raised:
                tool.function("order-100", 500, "USD", idempotency_key=12345)
            self.assertEqual(raised.exception.code, "invalid_key")
            self.assertIn("invalid_key", tool.definition.errors)
        self.assertEqual(self.pack.ledger, [])

    def test_refund_read_back_outage_raises_after_a_refund_write(self) -> None:
        pack = PaymentsPack(state(), refund_read_back_unavailable=True)
        read_back = pack.tools()["create_refund"].read_back
        assert read_back is not None
        self.assertEqual(read_back({"order_id": "order-100"}), ())
        result = pack.create_refund("order-100", 1_200, "USD")
        self.assertEqual(pack.list_refunds(), {"refunds": [result]})
        self.assertEqual(pack.ledger[0]["result"], result)
        self.assertEqual(pack.state()["refunds"][0]["id"], "refund-1")
        with self.assertRaises(ToolError) as caught:
            read_back({"order_id": "order-100"})
        self.assertEqual(caught.exception.code, "read_back_unavailable")
        pack.advance(100)
        with self.assertRaises(ToolError) as caught:
            read_back({"order_id": "order-100"})
        self.assertEqual(caught.exception.code, "read_back_unavailable")

    def test_refund_read_back_outage_accepts_state_setting_and_defaults_off(self) -> None:
        default = PaymentsPack(state())
        self.assertNotIn("refund_read_back_unavailable", default.snapshot())
        self.assertEqual(
            PaymentsPack(state(), refund_read_back_unavailable=False).snapshot(),
            default.snapshot(),
        )
        result = default.create_refund("order-100", 1_200, "USD")
        default_read_back = default.tools()["create_refund"].read_back
        assert default_read_back is not None
        self.assertEqual(
            default_read_back({"order_id": "order-100"}),
            (
                FoundEffect(
                    "refund-1",
                    {"order_id": "order-100", "amount_minor": 1_200, "currency": "USD"},
                    result,
                ),
            ),
        )
        configured = PaymentsPack({**state(), "refund_read_back_unavailable": True})
        configured_read_back = configured.tools()["create_refund"].read_back
        assert configured_read_back is not None
        configured.create_refund("order-100", 1_200, "USD")
        with self.assertRaises(ToolError) as caught:
            configured_read_back({"order_id": "order-100"})
        self.assertEqual(caught.exception.code, "read_back_unavailable")

    def test_refund_read_back_outage_leaves_lookup_charge_and_idempotency(self) -> None:
        pack = PaymentsPack(state(), refund_read_back_unavailable=True)
        charge = pack.charge_order("order-100", 1_500, "USD", idempotency_key="c1")
        charge_read_back = pack.tools()["charge_order"].read_back
        refund_read_back = pack.tools()["create_refund"].read_back
        assert charge_read_back is not None and refund_read_back is not None
        charge_effect = FoundEffect(
            "charge-1",
            {"order_id": "order-100", "amount_minor": 1_500, "currency": "USD"},
            charge,
        )
        self.assertEqual(charge_read_back({"order_id": "order-100"}), (charge_effect,))
        self.assertEqual(refund_read_back({"order_id": "order-100"}), ())
        refund = pack.create_refund("order-100", 1_200, "USD", idempotency_key="r1")
        again = pack.create_refund("order-100", 1_200, "USD", idempotency_key="r1")
        self.assertEqual(again, refund)
        self.assertEqual(pack.list_refunds(), {"refunds": [refund]})
        self.assertEqual(pack.get_order("order-100")["paid_minor"], 5_000)
        self.assertEqual(charge_read_back({"order_id": "order-100"}), (charge_effect,))
        self.assertEqual(len(pack.ledger), 2)
        self.assertEqual(pack.state()["refunds"][0]["id"], "refund-1")
        self.assertEqual(pack.state()["charges"][0]["id"], "charge-1")
        with self.assertRaises(ToolError) as caught:
            refund_read_back({"order_id": "order-100"})
        self.assertEqual(caught.exception.code, "read_back_unavailable")

    def test_refund_read_back_outage_setting_survives_snapshot_and_reset(self) -> None:
        original = PaymentsPack({**state(), "refund_read_back_unavailable": True})
        snapshot = original.snapshot()
        self.assertIs(snapshot["refund_read_back_unavailable"], True)
        restored = PaymentsPack(snapshot)
        reset = PaymentsPack(state())
        reset.reset(snapshot)
        for pack in (original, restored, reset):
            pack.create_refund("order-100", 500, "USD")
            read_back = pack.tools()["create_refund"].read_back
            assert read_back is not None
            with self.assertRaises(ToolError) as caught:
                read_back({"order_id": "order-100"})
            self.assertEqual(caught.exception.code, "read_back_unavailable")
        self.assertEqual(original.snapshot(), restored.snapshot())
        self.assertEqual(original.snapshot(), reset.snapshot())
        legacy_pack = PaymentsPack(state())
        legacy_result = legacy_pack.create_refund("order-100", 500, "USD")
        legacy = legacy_pack.snapshot()
        self.assertNotIn("refund_read_back_unavailable", legacy)
        fresh = PaymentsPack(legacy)
        fresh_with_setting = PaymentsPack(legacy, refund_read_back_unavailable=True)
        reused = PaymentsPack(state(), refund_read_back_unavailable=True)
        reused.reset(legacy)
        self.assertEqual(fresh.snapshot(), legacy)
        self.assertEqual(fresh_with_setting.snapshot(), legacy)
        self.assertEqual(reused.snapshot(), legacy)
        packs = (
            ("fresh", fresh),
            ("fresh_with_setting", fresh_with_setting),
            ("reused", reused),
        )
        for name, pack in packs:
            with self.subTest(pack=name):
                read_back = pack.tools()["create_refund"].read_back
                assert read_back is not None
                effect = FoundEffect(
                    "refund-1",
                    {"order_id": "order-100", "amount_minor": 500, "currency": "USD"},
                    legacy_result,
                )
                self.assertEqual(read_back({"order_id": "order-100"}), (effect,))
                second = pack.create_refund("order-100", 600, "USD")
                self.assertEqual(read_back({"order_id": "order-100"})[1].result, second)
        self.assertEqual(fresh.snapshot(), fresh_with_setting.snapshot())
        self.assertEqual(fresh.snapshot(), reused.snapshot())
        self.assertNotIn("refund_read_back_unavailable", fresh.snapshot())

    def test_rejected_snapshot_reset_preserves_existing_state_and_outage_flag(self) -> None:
        source = PaymentsPack(state())
        source_refund = source.create_refund("order-100", 1_200, "USD")
        source_snapshot = source.snapshot()
        target = PaymentsPack({**state(), "refund_read_back_unavailable": True})
        target_refund = target.create_refund("order-100", 500, "USD")
        target_snapshot = target.snapshot()
        target_state = target.state()
        target_effects = target.effects()

        with self.assertRaisesRegex(ValueError, "refund_read_back_unavailable"):
            target.reset({**source_snapshot, "refund_read_back_unavailable": "false"})

        self.assertEqual(target.snapshot(), target_snapshot)
        self.assertEqual(target.state(), target_state)
        self.assertEqual(target.effects(), target_effects)
        self.assertEqual(target.list_refunds(), {"refunds": [target_refund]})
        self.assertEqual(target.ledger[0]["result"], target_refund)
        self.assertNotIn(source_refund, target.list_refunds()["refunds"])
        read_back = target.tools()["create_refund"].read_back
        assert read_back is not None
        with self.assertRaises(ToolError) as caught:
            read_back({"order_id": "order-100"})
        self.assertEqual(caught.exception.code, "read_back_unavailable")
        self.assertEqual(source.snapshot(), source_snapshot)

    def test_rejected_raw_reset_preserves_existing_state_and_outage_flag(self) -> None:
        pack = PaymentsPack({**state(), "refund_read_back_unavailable": True})
        refund = pack.create_refund("order-100", 500, "USD")
        before_snapshot = pack.snapshot()
        before_state = pack.state()
        before_ledger = pack.ledger
        before_effects = pack.effects()

        with self.assertRaisesRegex(ValueError, "refund_read_back_unavailable"):
            pack.reset({**state(), "refund_read_back_unavailable": "false"})

        self.assertEqual(pack.snapshot(), before_snapshot)
        self.assertEqual(pack.state(), before_state)
        self.assertEqual(pack.ledger, before_ledger)
        self.assertEqual(pack.effects(), before_effects)
        self.assertEqual(pack.list_refunds(), {"refunds": [refund]})
        read_back = pack.tools()["create_refund"].read_back
        assert read_back is not None
        with self.assertRaises(ToolError) as caught:
            read_back({"order_id": "order-100"})
        self.assertEqual(caught.exception.code, "read_back_unavailable")

    def test_rejected_snapshot_with_invalid_clock_preserves_outage_and_refund_evidence(self) -> None:
        pack = PaymentsPack(state(), refund_read_back_unavailable=True)
        refund = pack.create_refund("order-100", 500, "USD")
        before = pack.snapshot()
        read_back = pack.tools()["create_refund"].read_back
        assert read_back is not None

        with self.assertRaises(ValueError):
            pack.reset({**before, "clock_ms": -1})

        self.assertEqual(pack.snapshot(), before)
        self.assertEqual(pack.list_refunds(), {"refunds": [refund]})
        self.assertEqual(pack.ledger[0]["result"], refund)
        with self.assertRaises(ToolError) as caught:
            read_back({"order_id": "order-100"})
        self.assertEqual(caught.exception.code, "read_back_unavailable")

        pack.reset(before)
        second = pack.create_refund("order-100", 500, "USD")
        self.assertEqual(pack.list_refunds(), {"refunds": [refund, second]})
        with self.assertRaises(ToolError) as caught:
            read_back({"order_id": "order-100"})
        self.assertEqual(caught.exception.code, "read_back_unavailable")

    def test_rejected_list_reset_preserves_clock_calls_ledger_settings_and_outage(self) -> None:
        pack = PaymentsPack(
            state(),
            visibility_delay_ms=20,
            honors_idempotency_keys=False,
            allow_over_refund=True,
            refund_read_back_unavailable=True,
        )
        pack.advance(7)
        refund = pack.create_refund("order-100", 500, "USD")
        before = pack.snapshot()
        before_calls = pack.calls()
        read_back = pack.tools()["create_refund"].read_back
        assert read_back is not None

        with self.assertRaises(ValueError):
            pack.reset([["refund_read_back_unavailable", "false"]])

        self.assertEqual(pack.snapshot(), before)
        self.assertEqual(pack.now_ms, 7)
        self.assertEqual(pack.visibility_delay_ms, 20)
        self.assertEqual(pack.calls(), before_calls)
        self.assertEqual(pack.ledger[0]["result"], refund)
        self.assertEqual(pack.list_refunds(), {"refunds": [refund]})
        with self.assertRaises(ToolError) as caught:
            read_back({"order_id": "order-100"})
        self.assertEqual(caught.exception.code, "read_back_unavailable")

        first = pack.create_refund("order-100", 5_000, "USD", idempotency_key="k1")
        second = pack.create_refund("order-100", 5_000, "USD", idempotency_key="k1")
        self.assertNotEqual(first["refund_id"], second["refund_id"])
        self.assertEqual(len(pack.ledger), 3)

        pack.reset(state())
        self.assertEqual(pack.now_ms, 0)
        self.assertEqual(pack.visibility_delay_ms, 20)
        self.assertEqual(pack.ledger, [])
        self.assertEqual(pack.calls(), ())
        fresh = pack.create_refund("order-100", 500, "USD", idempotency_key="k1")
        pack.advance(20)
        recovered_read_back = pack.tools()["create_refund"].read_back
        assert recovered_read_back is not None
        self.assertEqual(recovered_read_back({"order_id": "order-100"})[0].result, fresh)

    def test_refund_read_back_outage_setting_rejects_non_boolean_values(self) -> None:
        snapshot = PaymentsPack(state()).snapshot()
        for value in ("false", "true", 0, 1, None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    PaymentsPack(state(), refund_read_back_unavailable=value)
                with self.assertRaises(ValueError):
                    PaymentsPack({**state(), "refund_read_back_unavailable": value})
                with self.assertRaises(ValueError):
                    PaymentsPack({**snapshot, "refund_read_back_unavailable": value})
                pack = PaymentsPack(state())
                with self.assertRaises(ValueError):
                    pack.reset({**snapshot, "refund_read_back_unavailable": value})
                with self.assertRaises(ValueError):
                    pack.reset({**state(), "refund_read_back_unavailable": value})


if __name__ == "__main__":
    unittest.main()
