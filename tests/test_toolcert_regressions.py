"""TOOL-016: each repeat needs its own evidence."""

from __future__ import annotations

import re
import unittest
from typing import Any

from plotarmor.interfaces import ToolError
from plotarmor.runtime.tools import describe
from plotarmor.schema import ReadBack
from plotarmor.toolcert import ToolCertResult, certify
from tests.toolcert_support import NOT_HERE, REFUND_DEF, Shop, schema


class RepeatTest(unittest.TestCase):
    def test_an_empty_key_writes_twice_even_when_a_number_holds(self) -> None:
        shop = Shop()
        rules = REFUND_DEF.input_schema
        fields = {**rules["properties"], "key": {"type": "string", "minLength": 1}}

        def refund(order_id: str, amount: int, key: Any = None) -> Any:
            return shop.create_refund(order_id, amount, str(key) if key else None)

        result = shop.certify(refund, define={"input_schema": {**rules, "properties": fields}})
        self.assertEqual(result.check("schema").status, "not_met", result.text())
        self.assertIn("key too short", result.check("schema").summary)

    def test_a_key_must_hold_for_another_value_of_an_enum(self) -> None:
        shop = Shop()
        rules = REFUND_DEF.input_schema
        fields = {**rules["properties"], "amount": {"type": "integer", "enum": [1, 3]}}

        def refund(order_id: str, amount: int, key: str | None = None) -> Any:
            shop.check(order_id, amount, key)
            if amount not in (1, 3):
                raise ToolError("bad_input", "send 1 or 3")
            return shop.create_refund(order_id, amount, key and f"{key}:{amount}")

        result = shop.certify(
            refund,
            define={"input_schema": {**rules, "properties": fields}},
            examples=[{"order_id": order, "amount": 1} for order in ("order-1", "order-2")],
        )
        self.assertEqual(result.check("idempotency").status, "not_met", result.text())

    def balances(
        self, *, start: int = 0, last_only: bool = False, wrong_retry: bool = False, decimal: bool = False
    ) -> ToolCertResult:
        balances = {"A": start, "B": start}
        last = None

        def credit(account: str, amount: int) -> dict:
            nonlocal last
            if account not in balances or type(amount) is not int:
                raise ValueError("send an account and a whole amount")
            if start or last_only:
                if not last_only or last != account:
                    balances[account] += amount
            elif wrong_retry and account == "A" and balances[account] == amount == 1:
                return {"amount": 99}
            else:
                balances[account] = amount
            last = account
            return {"amount": float(amount) if decimal and account == "A" and amount == 3 else amount}

        tool = describe(
            credit,
            {
                "side_effect": "write",
                "idempotency": "natural",
                "timeout_ms": 1000,
                "identity_fields": "account",
                "content_fields": "amount",
                "output_schema": schema({"amount": {"type": "integer"}}, ("amount",)),
                "not_applicable": NOT_HERE,
            },
        )
        examples = [("A", 1), ("B", 1)]
        if decimal:
            examples.extend([("A", 2), ("A", 3)])
        result = certify(
            tool,
            environment="sandbox",
            examples=[{"account": a, "amount": n} for a, n in examples],
            state=lambda: {"accounts": [{"id": a, "balance": n} for a, n in balances.items()]},
            now_ms=lambda: 0,
            wait_ms=lambda _: None,
        )
        result.verify()
        return result

    def test_a_large_balance_is_not_a_timestamp(self) -> None:
        result = self.balances(start=10**9)
        self.assertEqual(result.check("idempotency").status, "not_met", result.text())

    def test_a_second_credit_to_an_existing_account_after_another_account(self) -> None:
        result = self.balances(last_only=True)
        self.assertEqual(result.check("idempotency").status, "not_met", result.text())

    def test_a_retry_must_answer_for_the_amount_sent(self) -> None:
        result = self.balances(wrong_retry=True)
        self.assertEqual(result.check("output").status, "not_met", result.text())
        self.assertIn("99", result.check("output").summary)

    def test_all_examples_about_the_same_account_are_tried(self) -> None:
        result = self.balances(decimal=True)
        self.assertEqual(result.check("output").status, "not_met", result.text())
        self.assertIn("3.0", result.check("output").summary)

    def test_key_age_includes_the_time_spent_on_other_probes(self) -> None:
        for lifetime, expected in ((100, "met"), (99, "not_met")):
            with self.subTest(lifetime=lifetime):
                shop = Shop()
                created: dict[str, int] = {}

                def refund(order_id: str, amount: int, key: str | None = None) -> Any:
                    if key is not None and shop.now - created.setdefault(key, shop.now) > lifetime:
                        shop.keys.pop(key, None)
                    return shop.create_refund(order_id, amount, key)

                result = shop.certify(refund, key_lasts_ms=100, define={"read_back": ReadBack(settle_ms=1)})
                self.assertEqual(result.check("idempotency").status, expected, result.text())

    def test_a_missed_key_deadline_is_not_evidence_for_or_against_the_tool(self) -> None:
        result = Shop().certify(key_lasts_ms=1, define={"read_back": ReadBack(settle_ms=2)})
        self.assertEqual(result.check("idempotency").status, "not_assessed", result.text())


class InterfaceTest(unittest.TestCase):
    def read(self, function: Any, example: Any, output: Any, **settings: Any) -> ToolCertResult:
        tool = describe(
            function,
            {
                "side_effect": "read",
                "timeout_ms": 1000,
                "output_schema": output,
                "not_applicable": {k: v for k, v in NOT_HERE.items() if k != "auth" or not settings},
            },
        )
        result = certify(
            tool,
            environment="sandbox",
            examples=[{"n": example}],
            state=lambda: {},
            now_ms=lambda: 0,
            wait_ms=lambda _: None,
            **settings,
        )
        result.verify()
        return result

    @staticmethod
    def answer(n: int) -> dict:
        if type(n) is not int:
            raise ValueError("send a number")
        return {"x": 1.0}

    def test_python_rejects_the_call_before_the_credential_hook_can_run(self) -> None:
        auth = {case: lambda: True for case in ("missing", "wrong", "expired", "no_permission")}
        result = self.read(self.answer, 1, {"type": "object"}, auth=auth)
        for check in ("auth", "permissions"):
            with self.subTest(check=check):
                self.assertEqual(result.check(check).status, "not_assessed", result.text())
                self.assertIn("hook", result.check(check).summary)

    def test_a_decimal_in_an_additional_field(self) -> None:
        result = self.read(self.answer, 1, {"type": "object", "additionalProperties": {"type": "integer"}})
        self.assertEqual(result.check("output").status, "not_met", result.text())
        self.assertIn("result.x", result.check("output").summary)

    def test_each_complete_alternative_can_allow_the_decimal(self) -> None:
        whole = schema({"x": {"type": "integer"}}, ("x",))
        number = schema({"x": {"type": "number"}}, ("x",))
        for options in ([whole, number], [number, whole], [whole, True]):
            with self.subTest(options=options):
                result = self.read(self.answer, 1, {"anyOf": options})
                self.assertTrue(result.certified, result.text())

    def test_a_number_in_an_unmatched_alternative_does_not_allow_the_decimal(self) -> None:
        whole = schema({"x": {"type": "integer"}}, ("x",))
        number = schema({"x": {"type": "number"}, "more": {"type": "string"}}, ("x", "more"))
        result = self.read(self.answer, 1, {"anyOf": [number, whole]})
        self.assertEqual(result.check("output").status, "not_met", result.text())

    def test_the_suggested_checks_work_when_pasted(self) -> None:
        def many(n: list[int]) -> bool:
            return True

        def either(n: int | str) -> bool:
            return True

        for function, good, bad in (
            (many, [[1], []], [["1"], [True], [1.5], "x"]),
            (either, [1, "x"], [[], True, 1.5]),
        ):
            with self.subTest(function=function.__name__):
                result = self.read(function, good[0], {"type": "boolean"})
                lines = [line for text in result.check("schema").missing for line in re.findall(r"`([^`]+)`", text)]
                self.assertTrue(lines, result.text())
                source = "def repaired(n):\n" + "".join(f"    {line}\n" for line in lines) + "    return n"
                namespace: dict[str, Any] = {}
                exec(source, namespace)  # noqa: S102 - the test pastes the report into its own function
                for value in good:
                    self.assertEqual(namespace["repaired"](value), value)
                for value in bad:
                    with self.assertRaises(ValueError):
                        namespace["repaired"](value)
