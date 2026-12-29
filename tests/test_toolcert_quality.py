"""What the first measurement showed (TOOL-016): defects that were certified, with their relatives, and good
tools that were refused. The labeled tools themselves are in measurements/toolcert."""

from __future__ import annotations

import datetime
import re
import unittest
from collections.abc import Callable
from typing import Any

from plotarmor.interfaces import ToolError
from plotarmor.runtime.tools import describe
from plotarmor.schema import Idempotency
from plotarmor.toolcert import ToolCertResult, certify, make_plan
from tests.toolcert_support import NOT_HERE, OTHER, REFUND, REFUND_DEF, Shop, certify_list, open_checks, schema

TEXT = {"type": "string"}


def ranged(**amount: Any) -> dict[str, Any]:
    fields = {**REFUND_DEF.input_schema["properties"], "amount": {"type": "integer", **amount}}
    return {"input_schema": {**REFUND_DEF.input_schema, "properties": fields}}


class QualityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.shop = Shop()

    def assert_refused(self, result: ToolCertResult, check: str, text: str) -> None:
        self.assertEqual(result.check(check).status, "not_met", result.text())
        self.assertIn(text, result.check(check).summary)
        self.assertFalse(result.certified)


class ForgottenKeyTest(QualityTest):
    def remembers(self, keep: Callable[[], None]) -> Callable[..., Any]:
        def refund(order_id: Any, amount: Any, key: Any = None) -> Any:
            keep()
            return self.shop.create_refund(order_id, amount, key)

        return refund

    def test_a_tool_that_keeps_only_the_newest_keys(self) -> None:
        for kept in (1, 2):
            with self.subTest(kept=kept):
                self.shop = shop = Shop()

                def forget(kept: int = kept, shop: Shop = shop) -> None:
                    while len(shop.keys) > kept:
                        del shop.keys[next(iter(shop.keys))]

                result = shop.certify(self.remembers(forget))
                self.assert_refused(result, "idempotency", "sent again with its old key, after newer keys")

    def test_a_tool_that_forgets_a_key_sooner_than_it_promises(self) -> None:
        for lasts, status in ((60_000, "met"), (3_600_000, "not_met")):
            with self.subTest(lasts=lasts):
                self.shop = shop = Shop()
                started = 0

                def forget(shop: Shop = shop) -> None:
                    if shop.now - started > 600_000:
                        shop.keys.clear()

                result = shop.certify(self.remembers(forget), key_lasts_ms=lasts)
                self.assertEqual(result.check("idempotency").status, status, result.text())
        self.assertIn("3600000 ms later", result.check("idempotency").summary)
        self.assertIn("say it with `key_lasts_ms`", Shop().certify().check("idempotency").summary)

    def natural(self, function: Callable[..., Any], **settings: Any) -> ToolCertResult:
        fields = {k: v for k, v in REFUND_DEF.input_schema["properties"].items() if k != "key"}
        define = {
            "idempotency": Idempotency.NATURAL, "key_argument": None,
            "input_schema": {**REFUND_DEF.input_schema, "properties": fields},
        }  # fmt: skip
        return self.shop.certify(function, define=define, **settings)

    def test_a_natural_tool_that_remembers_only_the_last_call(self) -> None:
        last: list[Any] = []

        def refund(order_id: Any, amount: Any) -> Any:
            self.shop.check(order_id, amount)
            if not last or last[0] != (order_id, amount):
                last[:] = [(order_id, amount), self.shop.write(order_id, amount)]
            return dict(last[1])

        self.assert_refused(self.natural(refund), "idempotency", "sent again, after one about another thing")

    def test_a_number_as_key_is_fine_if_it_holds(self) -> None:
        def loose(order_id: Any, amount: Any, key: Any = None, *, ignore: bool = False) -> Any:
            self.shop.check(order_id, amount)
            if key in self.shop.keys:
                return dict(self.shop.keys[key])
            refund = self.shop.write(order_id, amount)
            if key is not None and not (ignore and isinstance(key, int)):
                self.shop.keys[key] = refund
            return refund

        result = self.shop.certify(loose)
        self.assertEqual(open_checks(result), {}, result.text())
        self.assertIn("Only a key of a wrong type went through, and it held", result.check("schema").summary)
        self.shop = Shop()
        result = self.shop.certify(lambda **a: loose(**a, ignore=True))
        self.assert_refused(result, "schema", "key as a number, and the same key again had a second effect")


class ChangingTypeTest(QualityTest):
    def answers(self, change: Callable[[dict[str, Any]], dict[str, Any]], **define: Any) -> ToolCertResult:
        def refund(order_id: Any, amount: Any, key: Any = None) -> Any:
            return change(self.shop.create_refund(order_id, amount, key))

        self.shop = Shop()
        return self.shop.certify(refund, define=define)

    def test_a_value_that_is_a_decimal_for_some_input(self) -> None:
        cases: list[tuple[str, Callable[[dict[str, Any]], bool]]] = [
            ("for one order", lambda r: r["order_id"] == "order-2"),
            ("for the largest amount", lambda r: r["amount"] == 1000),
            ("always", lambda r: True),
        ]
        for name, odd in cases:
            with self.subTest(name):
                result = self.answers(
                    lambda r, odd=odd: {**r, "amount": float(r["amount"])} if odd(r) else r,
                    **ranged(minimum=1, maximum=1000),
                )
                self.assert_refused(result, "output", "a decimal, and not a whole number")

    def test_a_value_that_is_text_for_a_large_amount(self) -> None:
        result = self.answers(
            lambda r: {**r, "amount": f"{r['amount']:,}"} if r["amount"] >= 1000 else r, **ranged(minimum=1, maximum=5000)
        )
        self.assert_refused(result, "output", "result.amount must be integer")

    def test_decimals_are_fine_where_the_schema_allows_them(self) -> None:
        number = {"anyOf": [{"type": "number"}, {"type": "null"}]}
        output = schema({"refund_id": TEXT, "order_id": TEXT, "amount": number}, ("refund_id",))
        result = self.answers(lambda r: {**r, "amount": float(r["amount"])}, output_schema=output)
        self.assertEqual(open_checks(result), {}, result.text())

    def test_an_answer_about_another_amount_is_noticed_without_read_back(self) -> None:
        result = self.shop.certify(
            lambda **a: {**self.shop.create_refund(**a), "amount": a["amount"] // 100 or 1}, define={"read_back": None}
        )
        self.assert_refused(result, "output", "had amount 100, but the answer says 1")


class AllowedInputTest(QualityTest):
    def refund(self, before: Callable[[Any], None], **define: Any) -> ToolCertResult:
        def refund(order_id: Any, amount: Any, key: Any = None) -> Any:
            if isinstance(amount, int):
                before(amount)
            return self.shop.create_refund(order_id, amount, key)

        self.shop = Shop()
        return self.shop.certify(refund, define={**ranged(minimum=1, maximum=1000), **define})

    def test_the_largest_allowed_value(self) -> None:
        def limit(largest: int, code: str, text: str) -> Callable[[Any], None]:
            def check(amount: Any) -> None:
                if amount > largest:
                    raise ToolError(code, text.format(amount))

            return check

        def breaks(amount: Any) -> None:
            {n: n for n in range(1000)}[min(amount, 1000)]

        self.assertEqual(open_checks(self.refund(limit(1000, "bad_input", "{} is too much"))), {})
        off_by_one = self.refund(limit(999, "bad_input", "{} is too much"))
        self.assert_refused(off_by_one, "schema", "refused it like a wrong value, with bad_input")
        self.assert_refused(self.refund(breaks), "schema", "broke with KeyError")

        def business(amount: Any) -> None:
            limit(1000, "bad_input", "at most 1000")(amount)
            limit(500, "over_refund", "the order was only {}")(amount)

        self.assertEqual(open_checks(self.refund(business)), {}, "a shop may refuse a refund that is too large")

    def test_a_field_that_only_the_schema_calls_optional(self) -> None:
        fields = {**REFUND_DEF.input_schema["properties"], "note": TEXT}
        define = {"input_schema": schema(fields, ("order_id", "amount"))}

        def needs_note(order_id: Any, amount: Any, key: Any = None, note: Any = None) -> Any:
            if not isinstance(note, str):
                raise ToolError("bad_input", "say why")
            return self.shop.create_refund(order_id, amount, key)

        noted = [{**REFUND, "note": "broken"}, {**OTHER, "note": "broken"}]
        result = self.shop.certify(needs_note, define=define, examples=noted,
                                   failures={"not_found": {**noted[0], "order_id": "order-9"}})
        self.assertEqual(open_checks(result), {"schema": "not_assessed"}, result.text())
        self.assertIn('"required" with note in input_schema', " ".join(result.check("schema").missing))

    def test_a_decimal_and_a_wrong_item(self) -> None:
        def rounds(order_id: Any, amount: Any, key: Any = None) -> Any:
            return self.shop.create_refund(order_id, int(amount) if isinstance(amount, float) else amount, key)

        self.assert_refused(self.shop.certify(rounds), "schema", "accepted a call with amount 1.5, a decimal")
        mail = schema({"to": {"type": "array", "items": TEXT}}, ("to",))
        result = certify_list(
            lambda to: {"items": [], "next": None} if isinstance(to, list) else [][0],
            define={"input_schema": mail, "pagination": None}, examples=[{"to": ["a@example.test"]}],
        )  # fmt: skip
        self.assert_refused(result, "schema", "accepted a call with to[0] as a number")


class GoodToolsTest(QualityTest):
    """Good tools with a short and true declaration are never told that they are wrong."""

    def test_an_error_code_that_nobody_declared(self) -> None:
        result = self.shop.certify(define={"errors": {}, "not_applicable": {}, "pagination": None}, failures={})
        self.assertNotIn("not_met", open_checks(result).values(), result.text())
        text = result.check("errors").summary
        self.assertIn('add `errors={"bad_input": "no_effect", "forbidden": "no_effect", "busy": "no_effect"}`', text)

    def test_the_lines_of_the_report_lead_to_a_certificate(self) -> None:
        """A plain function with type hints and a short declaration. Everything that the report asks for is
        pasted as it stands, and then the tool is certified."""
        source = "def send_voucher(customer_id: str, amount: int) -> dict:\n{checks}    return save(customer_id, amount)\n"
        declared: dict[str, Any] = {
            "side_effect": "write", "timeout_ms": 1000, "identity_fields": "customer_id", "content_fields": "amount",
        }  # fmt: skip

        def test(checks: str) -> ToolCertResult:
            vouchers: list[dict[str, Any]] = []

            def save(customer_id: Any, amount: Any) -> Any:
                vouchers.append({"voucher_id": f"v-{len(vouchers)}", "customer_id": customer_id, "amount": amount})
                return dict(vouchers[-1])

            space: dict[str, Any] = {"save": save}
            exec(source.format(checks=checks), space)  # noqa: S102 - the text of this test
            settings = {**declared}
            if settings.pop("read", False):
                settings |= {"effect_id_field": "voucher_id", "read_back": lambda who: [v for v in vouchers if v["customer_id"] == who["customer_id"]]}
            return certify(
                describe(space["send_voucher"], settings), environment="sandbox", now_ms=lambda: 0, wait_ms=lambda _: None,  # type: ignore[arg-type]
                examples=[{"customer_id": "c-1", "amount": 20}], state=lambda: {"v": [{"id": v["voucher_id"], **v} for v in vouchers]},
            )  # fmt: skip

        first = test("")
        found = open_checks(first)
        self.assertEqual(set(found.values()), {"not_assessed"}, first.text())
        lines = [line for check in first.checks for text in check.missing for line in re.findall(r"`([^`]+)`", text)[:1]]
        checks = "".join(f"    {line}\n" for line in lines if line.startswith("if "))
        self.assertEqual(checks.count("raise ValueError"), 2, first.text())
        for line in lines:
            if line.startswith(("output_schema=", "not_applicable=")):
                name, _, value = line.partition("=")
                more = eval(value)  # noqa: S307 - what the report says is Python
                declared[name] = {**declared.get(name, {}), **more} if name == "not_applicable" else more
        declared["read"] = True  # read_back is a function, so nobody can write it for the user
        self.assertEqual(open_checks(test(checks)), {}, test(checks).text())

    def test_what_python_refuses_never_ran(self) -> None:
        def look_up(name: str) -> dict:
            if not isinstance(name, str):
                raise ValueError("send a name")
            return {"name": name}

        tool = describe(look_up, {"side_effect": "write", "timeout_ms": 10, "not_applicable": NOT_HERE})
        result = certify(tool, environment="sandbox", examples=[{"name": "ada"}])
        text = result.check("schema").summary
        self.assertNotIn("without name", text, "Python refuses that call before the function starts")
        self.assertIn("name as a number, but nobody can see whether it wrote", text)
        self.assertIn('or "read" if it never writes', " ".join(self.undeclared(look_up).check("side_effect").missing))

    def undeclared(self, function: Any) -> ToolCertResult:
        return certify(describe(function, {}), environment="sandbox", examples=[{"name": "ada"}])

    def set_plan(self, touch: Callable[[dict[str, Any]], None], single: bool = False) -> ToolCertResult:
        users = {"u-1": {"plan": "free", "changed_at": "2030-01-01T00:00:00"}, "u-2": {"plan": "free", "changed_at": "2030-01-01T00:00:00"}}
        active = {"plan": "free"}

        def set_plan(user_id: str, plan: str) -> dict:
            if not isinstance(user_id, str) or not isinstance(plan, str):
                raise ValueError("send text")
            if user_id not in users:
                raise LookupError("no such user")
            (active if single else users[user_id])["plan"] = f"{user_id} {plan}" if single else plan
            touch(users[user_id])
            return {"user_id": user_id, "plan": plan}

        output = schema({"user_id": TEXT, "plan": TEXT}, ("user_id", "plan"))
        tool = describe(set_plan, {
            "side_effect": "write", "idempotency": "natural", "timeout_ms": 10, "identity_fields": "user_id",
            "content_fields": "plan", "output_schema": output, "not_applicable": NOT_HERE,
        })  # fmt: skip
        return certify(
            tool, environment="sandbox", examples=[{"user_id": "u-1", "plan": "pro"}, {"user_id": "u-2", "plan": "pro"}],
            state=lambda: {"users": [{"id": i, **u} for i, u in users.items()], "active": [{"id": "active", **active}]},
        )  # fmt: skip

    def test_a_repeat_may_set_a_newer_time_but_not_a_higher_number(self) -> None:
        def newer(user: dict[str, Any]) -> None:
            user["changed_at"] = datetime.datetime.now().isoformat()

        result = self.set_plan(newer)
        self.assertEqual(open_checks(result), {}, result.text())
        self.assertIn("needs none", result.check("read_back").summary)

        def counts(user: dict[str, Any]) -> None:
            user["changes"] = user.get("changes", 0) + 1

        self.assert_refused(self.set_plan(counts), "idempotency", "The same call had a second effect")

    def test_a_tool_that_sets_one_thing_for_everybody(self) -> None:
        result = self.set_plan(lambda user: None, single=True)
        self.assertEqual(open_checks(result), {}, result.text())

    def test_a_shop_that_refuses_a_second_refund(self) -> None:
        def once(order_id: Any, amount: Any, key: Any = None) -> Any:
            self.shop.check(order_id, amount, key)
            if key not in self.shop.keys and any(r["order_id"] == order_id for r in self.shop.refunds):
                raise ToolError("already_refunded", "this order was refunded")
            return self.shop.create_refund(order_id, amount, key)

        result = self.shop.certify(once)
        self.assertEqual(open_checks(result), {}, result.text())

    def test_more_values_never_need_a_higher_limit(self) -> None:
        self.assertEqual(make_plan(self.shop.refund_test(max_effects=4)).effects, 4)


if __name__ == "__main__":
    unittest.main()
