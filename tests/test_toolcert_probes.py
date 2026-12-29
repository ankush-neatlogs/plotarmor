"""Each probe passes on a good tool and fails on a tool with exactly that defect (TOOL-003 to TOOL-009,
TOOL-012, TOOL-015). The numbers in brackets are the benchmark scenarios that ask for it."""

from __future__ import annotations

import json
import threading
import time
import unittest
from typing import Any

from plotarmor.contract import Status
from plotarmor.interfaces import ToolError, ToolTimeout
from plotarmor.schema import SideEffectKind
from plotarmor.toolcert import NotATestSystem, Policy, ToolCertResult, certify, claim, make_plan
from tests.toolcert_support import (
    ITEMS,
    LIST_DEF,
    OTHER,
    REFUND,
    REFUND_DEF,
    Shop,
    certify_list,
    list_items,
    open_checks,
    schema,
)


class ProbeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.shop = Shop()

    def assert_only(self, result: ToolCertResult, check: str, status: str, text: str) -> None:
        self.assertEqual(open_checks(result), {check: status}, result.text())
        self.assertIn(text, result.check(check).summary)

    # --- Input (SCN-001, SCN-002) -------------------------------------------------------------------

    def test_wrong_calls_that_go_through_are_named(self) -> None:
        shop = self.shop

        def refund(order_id: Any = "order-1", amount: Any = 1, key: Any = None, **_: Any) -> Any:
            return shop.create_refund(order_id, amount, key)

        def lenient(order_id: Any, amount: Any, key: Any = None) -> Any:
            return shop.create_refund(order_id, int(amount), key)

        def any_amount(order_id: Any, amount: Any, key: Any = None) -> Any:
            shop.check(order_id, max(amount, 1), key)
            if key in shop.keys:
                return dict(shop.keys[key])
            shop.keys[key] = shop.write(order_id, amount)
            return dict(shop.keys[key])

        cases = [
            (refund, "accepted a call without order_id, and it had an effect"),
            (refund, "accepted a call with an unknown field"),
            (any_amount, "accepted a call with amount 0, below the minimum, and it had an effect"),
        ]
        for function, text in cases:
            with self.subTest(text):
                self.shop = shop = Shop()
                result = shop.certify(function, failures={"not_found": {**OTHER, "order_id": "order-9"}})
                self.assertEqual(result.check("schema").status, Status.NOT_MET)
                self.assertIn(text, result.check("schema").summary)
        self.shop = shop = Shop()
        fields = {**REFUND_DEF.input_schema["properties"], "amount": {"type": "integer"}}
        define = {"input_schema": {**REFUND_DEF.input_schema, "properties": fields}}
        result = shop.certify(lambda **a: lenient(**{**a, "amount": 5 if a["amount"] == "text" else a["amount"]}), define=define)
        self.assertIn("with amount as text", result.check("schema").summary)

    def test_a_refusal_that_writes_all_the_same(self) -> None:
        def writes_then_checks(order_id: Any, amount: Any, key: Any = None) -> Any:
            if not isinstance(order_id, str):
                self.shop.write("order-1", 1)
            return self.shop.create_refund(order_id, amount, key)

        result = self.shop.certify(writes_then_checks)
        self.assertEqual(result.check("schema").status, Status.NOT_MET)
        self.assertIn("refused a call with order_id as a number, but wrote", result.check("schema").summary)

    def test_a_schema_that_forbids_nothing_or_that_cannot_be_decided(self) -> None:
        open_schema = {"type": "object", "properties": {"shelf": {}}}
        result = certify_list(lambda **_: list_items("a"), define={"input_schema": open_schema, "pagination": None})
        self.assertIn("allows everything", result.check("schema").summary)
        exotic = schema({"shelf": {"type": "string", "multipleOf": 2}, "cursor": {"type": "string"}}, ("shelf",))
        check = certify_list(define={"input_schema": exotic}).check("schema")
        self.assertEqual(check.status, Status.NOT_ASSESSED)
        self.assertIn("multipleOf", check.summary)

    def test_a_valid_call_that_the_tool_does_not_take(self) -> None:
        def needs_key(order_id: Any, amount: Any, key: Any = None) -> Any:
            self.shop.check(order_id, amount, key)
            return self.shop.create_refund(order_id, amount, {"k": key}["k"] if key else [][0])

        result = self.shop.certify(needs_key)
        self.assertIn("The schema allows a call with only the required fields", result.check("schema").summary)
        self.assertIn("IndexError", result.check("schema").summary)

    # --- Output (SCN-009) ----------------------------------------------------------------------------

    def test_an_answer_of_the_wrong_type_names_the_field(self) -> None:
        def text_amount(order_id: Any, amount: Any, key: Any = None) -> Any:
            return {**self.shop.create_refund(order_id, amount, key), "amount": str(amount)}

        result = self.shop.certify(text_amount)
        self.assertEqual(result.check("output").status, Status.NOT_MET)
        self.assertIn("result.amount must be integer", result.check("output").summary)
        self.shop = Shop()
        self.assert_only(self.shop.certify(define={"output_schema": None}), "output", "not_assessed", "does not say")

    # --- Time (SCN-005) ------------------------------------------------------------------------------

    def test_a_tool_that_takes_too_long_on_the_clock_of_the_sandbox(self) -> None:
        def slow(order_id: Any, amount: Any, key: Any = None) -> Any:
            refund = self.shop.create_refund(order_id, amount, key)
            self.shop.wait(10_000)
            return refund

        result = self.shop.certify(slow, define={"timeout_ms": 2000})
        self.assert_only(result, "timeout", "not_met", "took 10000 ms. It declares 2000 ms")
        self.assertEqual((result.check("timeout").measured, result.check("timeout").limit), (10_000, 2_000))

    def test_a_tool_that_hangs_does_not_hang_the_test(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)

        def hangs(order_id: Any, amount: Any, key: Any = None) -> Any:
            self.shop.check(order_id, amount, key)
            release.wait(30)

        started = time.monotonic()
        result = self.shop.certify(hangs, define={"timeout_ms": 50})
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(result.check("timeout").status, Status.NOT_MET)
        self.assertIn("had not ended after 1100 ms. It declares 50 ms", result.check("timeout").summary)
        self.assertNotEqual(result.check("idempotency").status, Status.MET)

    def test_a_write_after_the_end_of_the_call(self) -> None:
        """The tool gives up in time, and its request is carried out all the same. With a slow system
        this is what the Shield must be able to rely on."""
        shop = self.shop
        late: list[Any] = []

        def gives_up(order_id: Any, amount: Any, key: Any = None) -> Any:
            late.append((order_id, amount))
            raise ToolTimeout("no answer within 500 ms")

        def wait(ms: int) -> None:
            shop.wait(ms)
            if ms >= 1000:
                while late:
                    shop.write(*late.pop())

        result = shop.certify(slow=gives_up, wait_ms=wait)
        self.assert_only(result, "timeout", "not_met", "still writing after its call had ended")
        self.shop = shop = Shop()

        def gives_up_well(order_id: Any, amount: Any, key: Any = None) -> Any:
            raise ToolTimeout("no answer within 500 ms")

        good = shop.certify(slow=gives_up_well)
        self.assertEqual(open_checks(good), {})
        self.assertIn("includes a slow system", good.check("timeout").summary)
        self.assertIn("never slow", Shop().certify().check("timeout").summary)

    def test_an_answer_that_is_not_finished(self) -> None:
        def later(order_id: Any, amount: Any, key: Any = None) -> Any:
            self.shop.check(order_id, amount, key)
            return (self.shop.write(order_id, amount) for _ in range(1))

        result = self.shop.certify(later)
        self.assertIn("does its work later", result.check("timeout").summary)
        self.assertFalse(result.certified)

    def test_an_async_tool(self) -> None:
        async def refund(order_id: Any, amount: Any, key: Any = None) -> Any:
            return self.shop.create_refund(order_id, amount, key)

        async def find(identity: Any) -> Any:
            return self.shop.find(identity)

        self.assertEqual(open_checks(self.shop.certify(refund, read_back=find)), {})

    # --- Side effects and permissions (SCN-010) ----------------------------------------------------------

    def test_a_read_that_writes(self) -> None:
        def counts(shelf: Any, cursor: Any = None) -> Any:
            page = list_items(shelf, cursor)
            self.shop.visits += 1
            return page

        result = certify_list(counts, state=self.shop.state)
        self.assertEqual(result.check("side_effect").status, Status.NOT_MET, result.text())
        self.assertIn("declared as a read, but the example call changed counters/visits", result.check("side_effect").summary)
        cited = json.dumps([ref.path for ref in result.check("side_effect").evidence])
        self.assertIn("observed.changed", cited)
        self.assertEqual(open_checks(certify_list()), {})
        self.assertEqual(open_checks(certify_list(state=None)), {"side_effect": "not_assessed"})

    def test_a_write_that_deletes_and_an_undeclared_side_effect(self) -> None:
        def moves(order_id: Any, amount: Any, key: Any = None) -> Any:
            refund = self.shop.create_refund(order_id, amount, key)
            self.shop.orders.discard("order-3")
            return refund

        def state() -> Any:
            return {**self.shop.state(), "orders": [{"id": order} for order in sorted(self.shop.orders)]}

        policy = Policy(tuple(SideEffectKind), ("refunds:write",))
        result = self.shop.certify(moves, define={"side_effect": SideEffectKind.WRITE}, state=state, policy=policy)
        self.assert_only(result, "side_effect", "not_met", "deleted orders/order-3")
        self.shop = Shop()
        result = self.shop.certify(define={"side_effect": SideEffectKind.UNKNOWN}, policy=policy)
        self.assert_only(result, "side_effect", "not_assessed", "does not declare its side effect. It wrote")

    def test_the_policy_decides_what_a_tool_may_ask_for(self) -> None:
        irreversible = (SideEffectKind.IRREVERSIBLE,)
        cases = [
            (Policy(irreversible, ("refunds:write", "more")), "met", "The policy allows"),
            (Policy(irreversible, ("refunds:read",)), "not_met", "asks for refunds:write, which the policy does not allow"),
            (Policy((SideEffectKind.READ,), ("refunds:write",)), "not_met", "side effect 'irreversible'"),
            (Policy(()), "not_met", "asks for refunds:write"),
            (None, "not_assessed", "asks for refunds:write, and no policy says whether it may"),
        ]
        for policy, status, text in cases:
            with self.subTest(text):
                check = Shop().certify(policy=policy).check("permissions")
                self.assertEqual(check.status, status)
                self.assertIn(text, check.summary)

    def test_a_permission_that_the_system_does_not_enforce(self) -> None:
        shop = self.shop
        good = {"missing": shop.refuse, "wrong": shop.refuse, "expired": shop.refuse}
        result = shop.certify(auth={**good, "no_permission": shop.create_refund})
        self.assert_only(result, "permissions", "not_met", "worked with credentials that lack the permission")
        self.assertEqual(open_checks(Shop().certify(auth={**good, "no_permission": shop.refuse})), {})

    # --- Credentials (SCN-003) -----------------------------------------------------------------------------

    def test_credentials(self) -> None:
        define: dict[str, Any] = {"not_applicable": {"pagination": "It lists nothing."}}
        self.assertEqual(open_checks(self.shop.certify(define=define)), {})
        for case in ("missing", "wrong", "expired"):
            with self.subTest(case):
                shop = Shop()
                auth = {"missing": shop.refuse, "wrong": shop.refuse, "expired": shop.refuse}
                result = shop.certify(define=define, auth={**auth, case: shop.create_refund})
                self.assert_only(result, "auth", "not_met", "worked with ")
                left_out = {name: function for name, function in auth.items() if name != case}
                result = Shop().certify(define=define, auth=left_out)
                self.assert_only(result, "auth", "not_assessed", f"Nobody tried it with {case} credentials")
        self.assertEqual(Shop().certify(define=define, auth={}).check("auth").status, Status.NOT_ASSESSED)
        self.assertEqual(Shop().certify(auth={}).check("auth").status, Status.NOT_APPLICABLE)

    def test_a_refusal_that_wrote_first(self) -> None:
        def late_check(order_id: Any, amount: Any, key: Any = None) -> Any:
            self.shop.write(order_id, amount)
            raise ToolError("forbidden", "no")

        shop = self.shop
        auth = {"missing": late_check, "wrong": shop.refuse, "expired": shop.refuse}
        self.assertIn("refused a call with no credentials, but wrote", shop.certify(auth=auth).check("auth").summary)

    # --- Rate limits (SCN-006) --------------------------------------------------------------------------------

    def test_rate_limits(self) -> None:
        define: dict[str, Any] = {"not_applicable": {"pagination": "It lists nothing."}}

        def fails(code: str, text: str, **fields: Any) -> Any:
            def limited(**_: Any) -> Any:
                error = ToolError(code, text)
                error.__dict__.update(fields)
                raise error

            return limited

        cases = [
            (fails("busy", "try again in 30 seconds"), "met", "says how long to wait"),
            (fails("busy", "too many calls", retry_after=30), "met", "says how long to wait"),
            (fails("busy", "too many calls"), "not_met", "does not say how long to wait"),
            (fails("oops", "wait 30 s"), "met", "writes nothing"),
            (None, "not_assessed", "Nobody tried a call over the limit"),
        ]
        for function, status, text in cases:
            with self.subTest(text, status=status):
                check = Shop().certify(define=define, rate_limited=function).check("rate_limits")
                self.assertEqual(check.status, status)
                self.assertIn(text, check.summary)
        check = self.shop.certify(define=define, rate_limited=self.shop.create_refund).check("rate_limits")
        self.assertEqual(check.status, Status.NOT_MET, "its owner said that this call is over the limit")

    # --- Pages (SCN-004) -------------------------------------------------------------------------------------------

    def test_pages(self) -> None:
        def paged(*pages: list[int], last: str | None = None) -> Any:
            def tool(shelf: Any, cursor: Any = None) -> Any:
                list_items(shelf, cursor)  # it refuses what a good tool refuses
                page = int(cursor or 0)
                items = [ITEMS[i] for i in pages[page]] if page < len(pages) else []
                return {"items": items, "next": str(page + 1) if page + 1 < len(pages) else last}

            return tool

        self.assertEqual(open_checks(certify_list(paged([0, 1], [2, 3], [4]))), {})
        cases = [
            (paged([0, 1], [1, 3], [4]), "not_met", "The same item is on pages 1 and 2. Item 3 of the list is on no page"),
            (paged([0, 1], [3, 4]), "not_met", "Item 3 of the list is on no page"),
            (paged([1, 0], [2, 3], [4]), "not_met", "another order"),
            (paged([0, 1], [2, 3], [4], last="1"), "not_met", "goes in a circle"),
            (paged([0, 1, 2, 3, 4]), "not_assessed", "only one page"),
        ]
        for function, status, text in cases:
            with self.subTest(text):
                self.assert_only(certify_list(function), "pagination", status, text)
        repeated = certify_list(cases[0][0]).check("pagination")
        self.assertGreaterEqual(len({ref.record_id for ref in repeated.evidence}), 4, "it cites both pages")

    def test_what_nobody_said_about_pages_is_open(self) -> None:
        self.assert_only(certify_list(all_items=None), "pagination", "not_assessed", "Nothing says what the whole list")
        found = certify_list(define={"pagination": None})
        self.assert_only(found, "pagination", "not_assessed", "does not say whether it returns long lists in pages")

    def test_a_cursor_that_no_page_gave(self) -> None:
        def trusting(shelf: Any, cursor: Any = None) -> Any:
            return list_items(shelf, cursor if cursor is None or not isinstance(cursor, str) or cursor.isdigit() else "0")

        result = certify_list(trusting)
        self.assertEqual(result.check("pagination").status, Status.NOT_MET)
        self.assertIn("accepted a cursor that no page gave", result.check("pagination").summary)


class SafetyTest(unittest.TestCase):
    def test_it_runs_only_where_the_caller_says_that_it_may_write(self) -> None:
        shop = Shop()
        for environment in ("production", "", "live", None):
            with self.subTest(environment), self.assertRaisesRegex(NotATestSystem, "sandbox or a test account"):
                shop.certify(environment=environment)
        with self.assertRaisesRegex(NotATestSystem, "say where this runs"):
            certify(shop.refund_test().tool)
        self.assertEqual(shop.refunds, [])

    def test_the_plan_comes_before_the_first_call(self) -> None:
        shop = Shop()
        said: list[str] = []

        def announce(text: str) -> None:
            self.assertEqual(shop.refunds, [])
            said.append(text)

        certify(shop.refund_test(), announce=announce)
        self.assertIn("5 effects will stay there", said[0])
        self.assertIn("starts no call after 10 effects", said[0])
        self.assertEqual(make_plan(shop.refund_test()).effects, 5)

    def test_the_number_of_effects_is_limited(self) -> None:
        shop = Shop()
        with self.assertRaisesRegex(ValueError, "makes 4 effects, and max_effects allows 3"):
            shop.certify(max_effects=3)
        self.assertEqual(shop.refunds, [])

        def accepts_all(order_id: Any = "order-1", amount: Any = 1, key: Any = None, **_: Any) -> Any:
            return shop.write(order_id, amount)

        result = shop.certify(accepts_all, max_effects=5, state=None, read_back=lambda i: [])
        self.assertLessEqual(len(shop.refunds), 5, "also when nobody can see the effects")
        self.assertFalse(result.certified)
        self.assertNotIn("met", {result.check("idempotency").status, result.check("schema").status})

    def test_a_state_that_moves_by_itself_is_refused_before_any_call(self) -> None:
        shop = Shop()
        ticks = iter(range(1000))
        with self.assertRaisesRegex(ValueError, "changes without any call"):
            shop.certify(state=lambda: {"clock": [{"id": "now", "ms": next(ticks)}]})
        with self.assertRaisesRegex(ValueError, "records with an `id`"):
            shop.certify(state=lambda: {"refunds": [{"no": "id"}]})
        self.assertEqual(shop.refunds, [])

    def test_what_is_left_behind(self) -> None:
        self.assertEqual(len(Shop().certify(state=None).left_behind or ()), 5)
        nobody = Shop().certify(state=None, define={"read_back": None})
        self.assertIsNone(nobody.left_behind)
        self.assertIn("Nobody can tell", nobody.text())

    def test_secrets_stay_out_of_the_record(self) -> None:
        def tool(order_id: Any, amount: Any, key: Any = None, token: Any = "", note: Any = "") -> Any:
            if token != "s3cr3t-value" or not isinstance(note, str):
                raise ToolError("bad_input", f"the token {token} is not good")
            return Shop.create_refund(shop, order_id, amount, key)

        shop = Shop()
        text = {"type": "string"}
        fields = {**REFUND_DEF.input_schema["properties"], "token": text, "note": text}
        define = {
            "input_schema": schema(fields, ("order_id", "amount", "token")),
            "redact": ("note",),
        }
        private = {"token": "s3cr3t-value", "note": "private-note"}
        result = shop.certify(
            tool, define=define, examples=[{**REFUND, **private}, {**OTHER, **private}],
            failures={"not_found": {**REFUND, **private, "order_id": "order-9"}},
        )  # fmt: skip
        self.assertEqual(open_checks(result), {}, result.text())
        stored = json.dumps(result.to_dict())
        self.assertNotIn("s3cr3t", stored)
        self.assertNotIn("private-note", stored)

    def test_without_examples_only_what_was_seen_counts(self) -> None:
        result = Shop().certify(examples=())
        self.assertEqual(result.check("schema").status, Status.NOT_ASSESSED)
        self.assertIn("the arguments of a call that works", " ".join(result.check("schema").missing))
        with self.assertRaisesRegex(ValueError, "example 1 does not fit the input schema"):
            Shop().certify(examples=[{"order_id": 1}])


class ClaimTest(unittest.TestCase):
    def test_all_tools_together_make_the_claim_of_the_agent(self) -> None:
        good = Shop().certify(), certify_list()
        self.assertEqual(claim(good).status, Status.MET)
        self.assertEqual(len(claim(good).checks), 22)
        self.assertEqual(claim((good[0], certify_list(all_items=None))).status, Status.NOT_ASSESSED)
        self.assertEqual(claim(()).status, Status.NOT_ASSESSED)
        self.assertEqual(good[1].tool, LIST_DEF)


if __name__ == "__main__":
    unittest.main()
