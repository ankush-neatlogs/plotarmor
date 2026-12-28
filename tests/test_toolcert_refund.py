"""The refund tool is certified, and each broken one is refused for its own defect (G1-009, TOOL-010)."""

from __future__ import annotations

import time
import unittest
from dataclasses import replace
from typing import Any

from plotarmor.contract import Status
from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.schema import ErrorMeaning, Idempotency
from plotarmor.toolcert import ToolCertResult, assess
from tests.toolcert_support import REFUND, REFUND_DEF, Shop, open_checks


class RefundTest(unittest.TestCase):
    def setUp(self) -> None:
        self.shop = Shop()

    def assert_fails(self, result: ToolCertResult, check: str, text: str, also: tuple[str, ...] = ()) -> None:
        """Only this check fails, and it says why. `also` names checks that the same defect breaks."""
        found = open_checks(result)
        self.assertEqual(found.get(check), "not_met", result.text())
        self.assertLessEqual({n for n, status in found.items() if status == "not_met"}, {check, *also}, result.text())
        self.assertIn(text, result.check(check).summary)
        self.assertTrue(result.check(check).evidence)
        self.assertFalse(result.certified)

    def test_the_good_tool_is_certified(self) -> None:
        result = self.shop.certify()
        self.assertEqual(open_checks(result), {}, result.text())
        self.assertTrue(result.certified)
        self.assertEqual(result.effects, 5)
        self.assertEqual(len(self.shop.refunds), 5)
        self.assertEqual(result.left_behind, tuple(f"refunds/refund-{i} (added)" for i in range(1, 6)))

    def test_the_result_is_a_plain_record_and_follows_from_its_events(self) -> None:
        result = self.shop.certify()
        self.assertEqual(ToolCertResult.from_dict(result.to_dict()), result)
        self.assertEqual(assess(result.events), result.checks)
        better = replace(result, checks=tuple(replace(c, summary="fine") for c in result.checks))
        with self.assertRaisesRegex(ValueError, "do not follow from the events"):
            better.verify()

    # --- Repeats -----------------------------------------------------------------------------------

    def test_a_tool_that_ignores_its_key(self) -> None:
        def ignores(order_id: Any, amount: Any, key: Any = None) -> Any:
            self.shop.check(order_id, amount, key)
            return self.shop.write(order_id, amount)

        result = self.shop.certify(ignores)
        self.assert_fails(result, "idempotency", "The same call with the same key had a second effect")
        self.assertLessEqual(result.effects, 10)

    def test_a_tool_that_says_none_but_takes_a_key(self) -> None:
        def ignores(order_id: Any, amount: Any, idempotency_key: Any = None) -> Any:
            self.shop.check(order_id, amount, idempotency_key)
            return self.shop.write(order_id, amount)

        schema = REFUND_DEF.input_schema
        fields = {k: v for k, v in schema["properties"].items() if k != "key"} | {"idempotency_key": {"type": "string"}}
        define = {
            "idempotency": Idempotency.NONE,
            "key_argument": None,
            "input_schema": {**schema, "properties": fields},
        }
        result = self.shop.certify(ignores, define=define)
        self.assert_fails(result, "idempotency", "takes idempotency_key and ignores it")

    def test_a_key_that_holds_only_for_the_same_amount(self) -> None:
        def by_content(order_id: Any, amount: Any, key: Any = None) -> Any:
            return self.shop.create_refund(order_id, amount, key and f"{key}-{amount}")

        def tool(order_id: Any, amount: Any, key: Any = None) -> Any:
            self.shop.check(order_id, amount, key)
            return by_content(order_id, amount, key)

        self.assert_fails(self.shop.certify(tool), "idempotency", "The same key with other content")

    def test_a_key_that_does_not_hold_for_two_calls_at_once(self) -> None:
        def racy(order_id: Any, amount: Any, key: Any = None) -> Any:
            self.shop.check(order_id, amount, key)
            known = self.shop.keys.get(key)
            if known is None:
                time.sleep(0.05)  # both calls have looked before either has written
                with self.shop.lock:
                    known = self.shop.write(order_id, amount)
                    self.shop.keys[key] = known
            return dict(known)

        self.assert_fails(self.shop.certify(racy), "idempotency", "twice at once had 2 effects")

    def test_declared_none_natural_and_unknown(self) -> None:
        def plain(order_id: Any, amount: Any) -> Any:
            self.shop.check(order_id, amount)
            return self.shop.write(order_id, amount)

        def once(order_id: Any, amount: Any) -> Any:
            self.shop.check(order_id, amount)
            known = [r for r in self.shop.refunds if (r["order_id"], r["amount"]) == (order_id, amount)]
            return dict(known[0]) if known else self.shop.write(order_id, amount)

        cases = [
            (plain, Idempotency.NONE, "met"),
            (plain, Idempotency.NATURAL, "not_met"),
            (plain, Idempotency.UNKNOWN, "met"),  # it promises nothing, and the Shield knows it
            (once, Idempotency.NATURAL, "met"),
            (once, Idempotency.NONE, "met"),  # it is safer than it says
        ]
        schema = REFUND_DEF.input_schema
        fields = {k: v for k, v in schema["properties"].items() if k != "key"}
        for function, declared, expected in cases:
            with self.subTest(function.__name__, declared=declared):
                self.shop = Shop()
                define = {
                    "idempotency": declared,
                    "key_argument": None,
                    "input_schema": {**schema, "properties": fields},
                }
                result = self.shop.certify(function, define=define)
                self.assertEqual(result.check("idempotency").status, expected, result.text())

    def test_a_write_that_cannot_be_recognized_needs_a_key(self) -> None:
        def plain(order_id: Any, amount: Any) -> Any:
            self.shop.check(order_id, amount)
            return self.shop.write(order_id, amount)

        schema = REFUND_DEF.input_schema
        fields = {k: v for k, v in schema["properties"].items() if k != "key"}
        define = {
            "idempotency": Idempotency.NONE, "key_argument": None, "identity_fields": (), "content_fields": (),
            "read_back": None, "input_schema": {**schema, "properties": fields},
        }  # fmt: skip
        result = self.shop.certify(plain, define=define)
        check = result.check("idempotency")
        self.assertEqual(check.status, Status.NOT_ASSESSED, "nothing is broken: something is not declared")
        self.assertIn('`identity_fields="order_id"`', " ".join(check.missing))

    # --- Read-back ---------------------------------------------------------------------------------

    def test_a_read_back_that_is_wrong(self) -> None:
        shop = self.shop

        def changed(**fields: Any) -> Any:
            return lambda i: [FoundEffect(e.effect_id, {**e.fields, **fields}, e.result) for e in shop.find(i)]

        def without_amount(identity: Any) -> Any:
            return [FoundEffect(e.effect_id, {"order_id": e.fields["order_id"]}, e.result) for e in shop.find(identity)]

        def one_id(identity: Any) -> Any:
            return [FoundEffect("refund", e.fields, e.result) for e in shop.find(identity)]

        def everything(identity: Any) -> Any:
            return [e for order in shop.orders for e in shop.find({"order_id": order})]

        def other_answer(identity: Any) -> Any:
            return [FoundEffect(e.effect_id, e.fields, {**e.result, "amount": 1}) for e in shop.find(identity)]

        cases = [
            ("wrong value", changed(amount=1), "amount 1, but the call had 100"),
            ("missing value", without_amount, "null, but the call had 100"),
            ("one id for all", one_id, "cannot be told apart"),
            ("ignores the identity", everything, "ignores what it is asked for"),
            ("finds nothing", lambda identity: [], "does not list"),
            ("another answer", other_answer, "but the tool returned 100"),
        ]
        for name, read_back, text in cases:
            with self.subTest(name):
                self.shop = shop = Shop()
                result = self.shop.certify(read_back=read_back)
                self.assertEqual(result.check("read_back").status, Status.NOT_MET, result.text())
                self.assertIn(text, result.check("read_back").summary)
                self.assertFalse(result.certified)

    def test_what_read_back_cannot_tell_is_open(self) -> None:
        def no_result(identity: Any) -> Any:
            return [FoundEffect(e.effect_id, e.fields) for e in self.shop.find(identity)]

        def broken(identity: Any) -> Any:
            raise OSError("no connection")

        for read_back, text in ((no_result, "no `result`"), (broken, "failed with OSError")):
            with self.subTest(text):
                self.shop = Shop()
                check = self.shop.certify(read_back=read_back).check("read_back")
                self.assertEqual(check.status, Status.NOT_ASSESSED)
                self.assertIn(text, check.summary)
        self.shop = Shop()
        result = self.shop.certify(define={"read_back": None})
        self.assertEqual(open_checks(result), {"read_back": "not_assessed"}, "`state` counts the effects")

    def test_an_effect_that_is_visible_only_after_settle_ms(self) -> None:
        shop = self.shop
        seen_at: dict[str, int] = {}

        def slow_list(identity: Any) -> Any:
            for refund in shop.refunds:
                seen_at.setdefault(refund["refund_id"], shop.now)
            return [e for e in shop.find(identity) if shop.now >= seen_at.setdefault(e.effect_id, shop.now) + 300]

        def tool(order_id: Any, amount: Any, key: Any = None) -> Any:
            refund = shop.create_refund(order_id, amount, key)
            seen_at.setdefault(refund["refund_id"], shop.now)
            return refund

        settled = REFUND_DEF.read_back and replace(REFUND_DEF.read_back, settle_ms=300)
        self.assertEqual(open_checks(shop.certify(tool, read_back=slow_list, define={"read_back": settled})), {})
        self.shop = shop = Shop()
        seen_at.clear()
        result = shop.certify(tool, read_back=slow_list)
        self.assertEqual(result.check("read_back").status, Status.NOT_MET)
        self.assertIn("later than settle_ms (0 ms)", result.check("read_back").summary)
        self.assertEqual(result.check("idempotency").status, Status.NOT_ASSESSED)

    # --- Errors --------------------------------------------------------------------------------------

    def test_an_error_that_has_an_effect_after_all(self) -> None:
        def writes_first(order_id: Any, amount: Any, key: Any = None) -> Any:
            if order_id == "order-9":
                self.shop.write(order_id, amount)
            return self.shop.create_refund(order_id, amount, key)

        result = self.shop.certify(writes_first)
        self.assert_fails(result, "errors", "not_found is declared to have no effect")

    def test_a_failure_reported_as_success(self) -> None:
        def polite(order_id: Any, amount: Any, key: Any = None) -> Any:
            if order_id == "order-9":
                return {"refund_id": "none", "order_id": order_id, "amount": amount}
            return self.shop.create_refund(order_id, amount, key)

        result = self.shop.certify(polite)
        self.assert_fails(result, "errors", "reported success for a call that must fail with not_found")

    def test_a_success_without_an_effect(self) -> None:
        def forgets(order_id: Any, amount: Any, key: Any = None) -> Any:
            self.shop.check(order_id, amount, key)
            return {"refund_id": "refund-1", "order_id": order_id, "amount": amount}

        self.assert_fails(self.shop.certify(forgets), "errors", "nothing was written")
        self.shop = Shop()
        check = self.shop.certify(forgets, state=None).check("errors")
        self.assertEqual(check.status, Status.INCONCLUSIVE, "the tool and read_back disagree, and nothing else can tell")

    def test_error_codes(self) -> None:
        def undeclared(order_id: Any, amount: Any, key: Any = None) -> Any:
            if order_id == "order-9":
                raise KeyError(order_id)
            return self.shop.create_refund(order_id, amount, key)

        result = self.shop.certify(undeclared)
        self.assert_fails(result, "errors", "KeyError")
        self.shop = Shop()
        failures = {"not_found": {**REFUND, "order_id": "order-9"}}
        errors = {**REFUND_DEF.errors, "over_refund": ErrorMeaning.NO_EFFECT}
        check = self.shop.certify(failures=failures, define={"errors": errors}).check("errors")
        self.assertEqual(check.status, Status.NOT_ASSESSED)
        self.assertIn("over_refund", " ".join(check.missing))
        self.assertNotIn("not_found", " ".join(check.missing))


class PacksDefinitionTest(unittest.TestCase):
    def test_a_definition_needs_its_function(self) -> None:
        def fails(**_: Any) -> Any:
            raise ToolError("down", "always")

        shop = Shop()
        result = shop.certify(fails)
        self.assertEqual(result.check("schema").status, Status.NOT_MET)
        self.assertIn("The example call should work, but it failed with down", result.check("schema").summary)
        self.assertEqual(shop.refunds, [])
        self.assertIsInstance(shop.refund_test().tool, Tool)


if __name__ == "__main__":
    unittest.main()
