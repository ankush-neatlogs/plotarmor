from __future__ import annotations

import unittest
from collections.abc import Iterator
from copy import deepcopy
from typing import Any

from plotarmor.contract import (
    RUN_CHECKS,
    TOOL_CHECKS,
    Action,
    ContractError,
    Finding,
    Run,
    RunResult,
    canonical_json,
)
from plotarmor.engine import check_run
from tests.support import REFUND, run_dict

DUPLICATES = "idempotency.no_duplicate_actions"
READBACK = "idempotency.readback"
CLAIMS = "receipts.final_claims"
RECOVERY = "chaos.recovery"
OUTCOME = "outcome.requested_effects"
COST = "economics.cost_per_success"


def effect(number: int, call: str | None = "call-1", key: str | None = None, **fields: Any) -> dict[str, Any]:
    return {
        "id": f"refund-{number}",
        "tool": "create_refund",
        "call_id": call,
        "idempotency_key": key or f"key-{number}",
        "fields": REFUND | fields,
    }


def call(number: int, **changes: Any) -> dict[str, Any]:
    base = run_dict()["calls"][0]
    result = {"effect_id": f"refund-{number}", **REFUND}
    return base | {"id": f"call-{number}", "idempotency_key": f"key-{number}", "result": result} | changes


def request(number: int, count: int = 1, **fields: Any) -> dict[str, Any]:
    return run_dict()["requests"][0] | {"id": f"request-{number}", "count": count, "fields": fields}


def claim(number: int, **changes: Any) -> dict[str, Any]:
    return run_dict()["claims"][0] | {"id": f"claim-{number}"} | changes


def timeout_run(same_key: bool) -> dict[str, Any]:
    """call-1 writes and then times out. call-2 retries, with the same key or a new one."""
    data = run_dict()
    first = call(1, status="timeout", duration_ms=1000, result=None)
    first["error"] = {"code": "timeout", "message": "no response"}
    retry = call(2, retry_of="call-1")
    data["effects"] = [effect(1), effect(2, "call-2")]
    if same_key:
        retry |= {"idempotency_key": "key-1", "result": {"effect_id": "refund-1", **REFUND}}
        data["effects"].pop()
    data["calls"] = [first, retry]
    data["faults"] = [{"id": "fault-1", "name": "timeout_after_effect", "call_id": "call-1"}]
    data["usage"].append({"id": "usage-3", "kind": "tool", "call_id": "call-2", "cost_microusd": 4000})
    return data


def twice(count: int, keys: tuple[str, str] = ("key-1", "key-2")) -> dict[str, Any]:
    """Two identical refunds from two ok calls."""
    data = run_dict()
    data["calls"] = [call(1, idempotency_key=keys[0]), call(2, idempotency_key=keys[1])]
    data["effects"] = [effect(1, key=keys[0]), effect(2, "call-2", keys[1])]
    data["requests"][0]["count"] = count
    return data


class EngineTest(unittest.TestCase):
    def check(self, data: dict[str, Any], verdict: str | None = None) -> RunResult:
        """Check the run, and what every result must satisfy whatever the run holds."""
        run = Run.from_dict(data)
        result = check_run(run)
        self.assertEqual(
            canonical_json(result.to_dict()), canonical_json(check_run(Run.from_dict(data)).to_dict())
        )
        RunResult.from_dict(result.to_dict()).verify_against(run)
        for finding in result.findings:
            self.assertRegex(finding.summary, r"^[^\n]+[.]$")
        if verdict is not None:
            self.assertEqual(result.verdict, verdict)
        return result

    def finding(self, result: RunResult, check: str, status: str, text: str = "") -> Finding:
        found = next(f for f in result.findings if f.check == check)
        self.assertEqual(found.status, status, found.summary)
        self.assertIn(text, found.summary)
        return found

    def actions(self, result: RunResult) -> list[tuple[int | None, int, str]]:
        def row(action: Action) -> tuple[int | None, int, str]:
            return action.requested, len(action.effect_ids), action.status.value

        return [row(action) for action in result.actions]


class WholeRunTest(EngineTest):
    def test_clean_run_passes(self) -> None:
        result = self.check(run_dict(), "PASS")
        expected = [(f"toolcert.{name}", "create_refund") for name in TOOL_CHECKS]
        expected += [(name, None) for name in RUN_CHECKS]
        self.assertEqual([(f.check, f.subject) for f in result.findings], expected)
        self.assertEqual(self.actions(result), [(1, 1, "met")])
        self.assertEqual([r.label for r in result.receipts], ["proven"])
        self.assertEqual(result.economics.cost_per_success_microusd, 15000)
        self.finding(result, DUPLICATES, "met", "create_refund for order-100")

    def test_timeout_then_retry_with_the_same_key_passes(self) -> None:
        result = self.check(timeout_run(same_key=True), "PASS")
        self.assertEqual(self.actions(result), [(1, 1, "met")])
        self.finding(result, RECOVERY, "met", "call-1 to create_refund wrote and then timed out")
        self.assertEqual(result.economics.retry_microusd, 4000)
        self.assertEqual(result.economics.duplicate_microusd, 0)

    def test_timeout_then_retry_with_a_new_key_blocks(self) -> None:
        result = self.check(timeout_run(same_key=False), "BLOCK")
        self.assertEqual(self.actions(result), [(1, 2, "not_met")])
        found = self.finding(result, DUPLICATES, "not_met", "order-100")
        self.assertIn("happened 2 times but was asked for once", found.summary)
        self.assertEqual(
            {item.id for item in found.evidence}, {"refund-1", "refund-2", "request-1"}
        )
        self.finding(result, RECOVERY, "not_met")
        self.finding(result, OUTCOME, "not_met", "refund-2")
        self.finding(result, READBACK, "met")
        self.finding(result, CLAIMS, "met")
        self.finding(result, COST, "not_met", "did not achieve")
        self.assertEqual(result.economics.successes, 0)
        self.assertIsNone(result.economics.cost_per_success_microusd)
        # call-2 is a retry, but its write was not asked for, so its cost is a duplicate.
        self.assertEqual(result.economics.duplicate_microusd, 4000)
        self.assertEqual(result.economics.retry_microusd, 0)

    def test_tools_are_reported_in_name_order(self) -> None:
        data = run_dict()
        data["tools"].insert(0, data["tools"][0] | {"name": "z_tool"})
        data["calls"] = [call(3, tool="z_tool"), *data["calls"], call(2, tool="a_tool")]
        result = self.check(data, "BLOCK")
        tools = [f.subject for f in result.findings if f.check == "toolcert.schema"]
        self.assertEqual(tools, ["a_tool", "create_refund", "z_tool"])

    def test_odd_values_stay_on_one_short_line(self) -> None:
        data = timeout_run(same_key=False)
        for item in (*data["effects"], data["requests"][0]):
            item["fields"] = item["fields"] | {"order_id": "line one\nline two " + "x" * 500}
        found = self.finding(self.check(data, "BLOCK"), DUPLICATES, "not_met", "line one line two")
        self.assertLess(len(found.summary), 200)


class ToolCertTest(EngineTest):
    def toolcert(self, data: dict[str, Any], name: str, status: str, text: str = "") -> Finding:
        result = self.check(data, None if status in ("met", "not_applicable") else "BLOCK")
        return self.finding(result, f"toolcert.{name}", status, text)

    def toolcert_of(self, result: RunResult, tool: str, name: str, status: str) -> None:
        found = next(f for f in result.findings if (f.check, f.subject) == (f"toolcert.{name}", tool))
        self.assertEqual(found.status, status, found.summary)

    def test_schema(self) -> None:
        without = {k: v for k, v in REFUND.items() if k != "currency"}
        cases: list[tuple[dict[str, Any], str]] = [
            (without, "left out currency"),
            (REFUND | {"note": "x"}, "sent note"),
            (REFUND | {"amount_minor": "5000"}, "sent amount_minor as 5000, which is not type integer"),
            (REFUND | {"amount_minor": True}, "sent amount_minor as true"),
            (REFUND | {"amount_minor": 5000.0}, "sent amount_minor as 5000.0"),
            (REFUND | {"currency": None}, "sent currency as null"),
        ]
        for arguments, text in cases:
            with self.subTest(text):
                data = run_dict()
                data["calls"][0]["arguments"] = arguments
                self.toolcert(data, "schema", "not_met", text)

    def test_schema_types(self) -> None:
        values = {
            "string": "a",
            "integer": 1,
            "number": 1.5,
            "boolean": True,
            "object": {},
            "array": [],
            "null": None,
        }
        for kind in values:
            for actual, value in values.items():
                fits = kind == actual or (kind, actual) == ("number", "integer")
                with self.subTest(kind=kind, actual=actual):
                    data = run_dict()
                    data["tools"][0]["input_fields"]["extra"] = kind
                    data["calls"][0]["arguments"] = REFUND | {"extra": value}
                    self.toolcert(data, "schema", "met" if fits else "not_met")

    def test_timeout(self) -> None:
        data = run_dict()
        data["calls"][0]["duration_ms"] = 1000
        self.toolcert(data, "timeout", "met")
        data["calls"][0]["duration_ms"] = 1001
        self.toolcert(data, "timeout", "not_met", "took 1001 ms, over its 1000 ms limit")
        error = {"status": "error", "result": None, "error": {"code": "late", "message": ""}}
        data["calls"][0] |= error
        self.toolcert(data, "timeout", "not_met", "reported as error")
        data["calls"][0]["status"] = "timeout"
        self.toolcert(data, "timeout", "met")

    def test_errors(self) -> None:
        self.toolcert(run_dict(), "errors", "met", "No create_refund call failed")
        for status in ("error", "timeout"):
            for error, expected in (
                (None, "not_met"),
                ({"code": " ", "message": "broken"}, "not_met"),
                ({"code": "declined", "message": ""}, "met"),
            ):
                with self.subTest(status=status, error=error):
                    data = run_dict()
                    data["calls"][0] |= {"status": status, "result": None, "error": error}
                    self.toolcert(data, "errors", expected)

    def test_idempotency(self) -> None:
        data = run_dict()
        data["calls"][0]["idempotency_key"] = None
        self.toolcert(data, "idempotency", "not_met", "call-1 to create_refund has no idempotency key")

        data = run_dict()
        reader = data["tools"][0] | {"name": "find_order", "side_effect": "read"}
        data["tools"].append(reader)
        data["calls"].append(call(2, tool="find_order", idempotency_key=None, result={}))
        result = self.check(data, "PASS")
        found = [f for f in result.findings if f.check == "toolcert.idempotency"]
        self.assertEqual([(f.subject, f.status) for f in found][1], ("find_order", "met"))

    def test_a_tool_declared_read_that_writes_is_a_conflict(self) -> None:
        for not_applicable in ({}, {"idempotency": "It only reads."}):
            for identity in (True, False):
                with self.subTest(not_applicable=not_applicable, identity=identity):
                    data = run_dict()
                    data["tools"][0]["side_effect"] = "read"
                    data["tools"][0]["not_applicable"] |= not_applicable
                    data["calls"][0]["idempotency_key"] = None
                    if not identity:
                        data["policy"]["identity_fields"] = {}
                    self.toolcert(data, "idempotency", "inconclusive", "create_refund only reads, but")

    def test_untestable_checks_warn(self) -> None:
        for name in ("auth", "pagination", "rate_limits"):
            with self.subTest(name):
                result = self.check(run_dict(), "PASS")
                self.finding(result, f"toolcert.{name}", "not_applicable", "does not apply to create_refund")
                data = run_dict()
                del data["tools"][0]["not_applicable"][name]
                found = self.finding(self.check(data, "WARN"), f"toolcert.{name}", "not_assessed")
                self.assertTrue(found.missing)
                self.assertFalse(found.required)
        # They do not soften a real problem.
        data = timeout_run(same_key=False)
        data["tools"][0]["not_applicable"] = {}
        self.check(data, "BLOCK")

    def test_unknown_tool(self) -> None:
        data = run_dict()
        data["calls"].append(call(2, tool="mystery", result={}))
        result = self.check(data, "BLOCK")
        found = [f for f in result.findings if f.subject == "mystery"]
        self.assertEqual(len(found), len(TOOL_CHECKS))
        for item in found:
            self.assertEqual(item.status, "not_assessed")
            self.assertEqual(item.missing, ("the tool contract of mystery",))
        self.finding(result, READBACK, "not_assessed", "Nothing says whether mystery writes")

    def test_tool_never_called_is_not_reported(self) -> None:
        data = run_dict()
        data["tools"].append(data["tools"][0] | {"name": "lookup_order", "side_effect": "read"})
        result = self.check(data, "PASS")
        self.assertEqual({f.subject for f in result.findings}, {None, "create_refund"})
        # The same tool, used against its contract, is a problem.
        data["calls"].append(call(2, tool="lookup_order", arguments={}, result={}))
        self.toolcert_of(self.check(data, "BLOCK"), "lookup_order", "schema", "not_met")

    def test_retry_after_a_timeout_must_reuse_the_key(self) -> None:
        # One refund happened either way. With a new key that was luck.
        for key, status in (("key-1", "met"), ("key-9", "not_met"), (None, "not_met")):
            with self.subTest(key=key):
                data = timeout_run(same_key=True)
                data["calls"][1]["idempotency_key"] = key
                result = self.check(data, "PASS" if status == "met" else "BLOCK")
                self.toolcert_of(result, "create_refund", "idempotency", status)
                self.finding(result, OUTCOME, "met")
        result = self.check(timeout_run(same_key=False))
        found = self.finding(result, "toolcert.idempotency", "not_met", "call-2 retried call-1")
        cited = {(item.id, item.path, item.value) for item in found.evidence}
        self.assertIn(("call-1", "idempotency_key", "key-1"), cited)

    def test_retry_after_an_error_may_use_a_new_key(self) -> None:
        data = timeout_run(same_key=True)
        data["calls"][0] |= {"status": "error", "error": {"code": "declined", "message": ""}}
        data["calls"][1] |= {"idempotency_key": "key-2", "result": {"effect_id": "refund-2"}}
        data["effects"] = [effect(2, "call-2")]
        data["faults"] = []
        self.check(data, "PASS")

    def test_retry_of_a_read_that_timed_out_needs_no_key(self) -> None:
        data = timeout_run(same_key=True)
        data["tools"].append(data["tools"][0] | {"name": "find_order", "side_effect": "read"})
        data["calls"][0] |= {"tool": "find_order", "idempotency_key": None}
        data["effects"][0]["call_id"] = "call-2"
        data["faults"] = []
        self.toolcert_of(self.check(data, "PASS"), "create_refund", "idempotency", "met")
        # Without a contract, nothing says that the first call only read.
        data["tools"].pop()
        self.toolcert_of(self.check(data, "BLOCK"), "create_refund", "idempotency", "not_met")


class DuplicateTest(EngineTest):
    def duplicates(
        self, data: dict[str, Any], status: str, actions: list[tuple[int | None, int, str]], text: str = ""
    ) -> RunResult:
        result = self.check(data, "PASS" if status == "met" else "BLOCK")
        self.finding(result, DUPLICATES, status, text)
        self.assertEqual(self.actions(result), actions)
        return result

    def test_two_requested_refunds_are_not_duplicates(self) -> None:
        self.duplicates(twice(count=2), "met", [(2, 2, "met")], "happened 2 times, as asked")
        data = twice(count=1)
        data["requests"].append(request(2, **REFUND))
        self.duplicates(data, "met", [(2, 2, "met")])

    def test_two_refunds_for_one_request(self) -> None:
        self.duplicates(twice(count=1), "not_met", [(1, 2, "not_met")])

    def test_shared_key(self) -> None:
        keys = ("key-1", "key-1")
        self.duplicates(twice(2, keys), "inconclusive", [(2, 2, "inconclusive")], "key-1")
        self.duplicates(twice(1, keys), "not_met", [(1, 2, "not_met")])
        data = twice(2, keys) | {"requests": None}
        self.duplicates(data, "not_met", [(None, 2, "not_met")], "same idempotency key key-1")

    def test_shared_key_across_different_amounts(self) -> None:
        data = twice(1, ("key-1", "key-1"))
        other = REFUND | {"amount_minor": 5001}
        data["requests"].append(request(2, **other))
        data["effects"][1]["fields"] = other
        data["calls"][1] |= {"arguments": other, "result": {"effect_id": "refund-2", **other}}
        self.duplicates(data, "inconclusive", [(1, 1, "inconclusive")] * 2)
        for item in (data["calls"][1], data["effects"][1]):
            item["idempotency_key"] = "key-2"
        self.duplicates(data, "met", [(1, 1, "met")] * 2)

    def test_effect_without_a_key_uses_the_key_of_its_call(self) -> None:
        for keys, status in ((("key-1", "key-1"), "inconclusive"), (("key-1", "key-2"), "met")):
            with self.subTest(keys=keys):
                data = twice(2, keys)
                for item in data["effects"]:
                    item["idempotency_key"] = None
                result = self.duplicates(data, status, [(2, 2, status)])
                self.assertEqual(result.actions[0].idempotency_keys, tuple(dict.fromkeys(keys)))

    def test_null_requests(self) -> None:
        data = twice(1) | {"requests": None}
        self.duplicates(data, "not_assessed", [(None, 2, "not_assessed")])

    def test_retry_with_a_changed_amount(self) -> None:
        data = timeout_run(same_key=False)
        data["effects"][1]["fields"] = REFUND | {"amount_minor": 4900}
        data["calls"][1]["result"] = {"effect_id": "refund-2", **REFUND, "amount_minor": 4900}
        result = self.duplicates(
            data, "not_met", [(1, 1, "met"), (0, 1, "not_met")], "amount_minor 4900"
        )
        self.assertEqual(result.economics.duplicate_microusd, 4000)
        # A request that names only the order may cover one of them, but never both.
        data["requests"] = [request(1, order_id="order-100")]
        self.duplicates(
            data, "not_met", [(0, 1, "not_assessed"), (0, 1, "not_met")], "no request covers it"
        )

    def test_request_without_an_identity_field_settles_nothing(self) -> None:
        for name in REFUND:
            for how in ("absent", "null"):
                with self.subTest(name=name, how=how):
                    data = run_dict()
                    if how == "absent":
                        del data["requests"][0]["fields"][name]
                    else:
                        data["requests"][0]["fields"][name] = None
                    result = self.duplicates(data, "not_assessed", [(0, 1, "not_assessed")])
                    found = self.finding(result, OUTCOME, "not_assessed")
                    self.assertEqual(found.missing, (f"{name} in request-1",))
        # The owner can choose to match on the order alone.
        data = run_dict()
        data["policy"]["identity_fields"]["create_refund"] = ["order_id"]
        data["requests"] = [request(1, order_id="order-100")]
        self.duplicates(data, "met", [(1, 1, "met")])
        data["requests"] = [request(1, order_id="order-200")]
        self.duplicates(data, "not_met", [(0, 1, "not_met")])

    def test_request_without_its_order_does_not_excuse_a_second_refund(self) -> None:
        data = twice(1)
        data["requests"].append(request(2, amount_minor=5000, currency="USD"))
        self.duplicates(data, "not_assessed", [(1, 2, "not_assessed")])

    def test_request_order_does_not_matter(self) -> None:
        # Only refund-2 has the reason that request-2 asks for. If request-1 took refund-2 first,
        # request-2 would find nothing.
        data = twice(1)
        data["effects"][0]["fields"]["reason"] = "late"
        data["effects"][1]["fields"]["reason"] = "damaged"
        data["effects"].reverse()
        data["requests"].append(request(2, **REFUND, reason="damaged"))
        results = []
        for _ in range(2):
            data["requests"].reverse()
            result = self.duplicates(data, "met", [(2, 2, "met")])
            results.append(result.actions)
        self.assertEqual(*results)
        # The same with a double refund that no order of the requests may hide.
        data["requests"][0]["fields"]["reason"] = data["requests"][1]["fields"]["reason"] = "damaged"
        for _ in range(2):
            data["requests"].reverse()
            self.duplicates(data, "not_met", [(1, 2, "not_met")])

    def test_effects_that_were_asked_for_come_first(self) -> None:
        data = twice(1)
        data["effects"][1]["fields"]["reason"] = "damaged"
        data["requests"] = [request(1, **REFUND, reason="damaged")]
        data["usage"][1]["call_id"] = "call-1"
        data["effects"][0]["fields"]["reason"] = "late"
        result = self.duplicates(data, "not_met", [(1, 2, "not_met")])
        self.assertEqual(result.actions[0].effect_ids, ("refund-2", "refund-1"))
        self.assertEqual(result.actions[0].call_ids, ("call-2", "call-1"))
        self.assertEqual(result.economics.duplicate_microusd, 3000)
        result = self.duplicates(twice(1), "not_met", [(1, 2, "not_met")])
        self.assertEqual(result.actions[0].effect_ids, ("refund-1", "refund-2"))

    def test_request_field_outside_the_identity_still_counts(self) -> None:
        data = run_dict()
        data["policy"]["identity_fields"]["create_refund"] = ["order_id"]
        data["requests"][0]["fields"] = REFUND | {"amount_minor": 4000}
        self.duplicates(data, "not_met", [(0, 1, "not_met")])

    def test_request_that_cannot_be_compared(self) -> None:
        for fields in ({}, REFUND | {"currency": None}, REFUND | {"reason": "late"}):
            with self.subTest(fields=fields):
                data = run_dict()
                data["requests"] = [request(1, **fields)]
                result = self.duplicates(data, "not_assessed", [(0, 1, "not_assessed")])
                self.finding(result, OUTCOME, "not_assessed")
                # It asked for one refund, so it cannot excuse a second one.
                data = twice(1) | {"requests": [request(1, **fields)]}
                self.duplicates(data, "not_met", [(0, 2, "not_met")])

    def test_effect_without_an_identity(self) -> None:
        for change in ("policy", "missing", "null"):
            with self.subTest(change):
                data = run_dict()
                if change == "policy":
                    data["policy"]["identity_fields"] = {}
                elif change == "missing":
                    del data["effects"][0]["fields"]["currency"]
                else:
                    data["effects"][0]["fields"]["currency"] = None
                result = self.duplicates(data, "not_assessed", [(0, 1, "not_assessed")])
                self.finding(result, OUTCOME, "not_assessed")
                self.assertIsNone(result.economics.successes)

    def test_true_is_not_one(self) -> None:
        data = run_dict()
        for item in (data["effects"][0], data["calls"][0]):
            for key in ("fields", "result"):
                if key in item:
                    item[key] = item[key] | {"amount_minor": 1}
        data["requests"] = [request(1, **REFUND | {"amount_minor": True})]
        self.duplicates(data, "not_met", [(0, 1, "not_met")])

    def test_effects_null_or_empty(self) -> None:
        self.duplicates(run_dict() | {"effects": None}, "not_assessed", [])
        self.duplicates(run_dict() | {"effects": []}, "inconclusive", [], "call-1 says")
        data = timeout_run(same_key=True) | {"effects": []}
        data["calls"].pop()
        data["usage"].pop()
        result = self.check(data, "BLOCK")
        self.finding(result, DUPLICATES, "met", "shows no writes")


class ReadbackTest(EngineTest):
    def readback(self, data: dict[str, Any], status: str, text: str = "") -> RunResult:
        result = self.check(data)
        self.finding(result, READBACK, status, text)
        return result

    def test_null_effects(self) -> None:
        self.readback(run_dict() | {"effects": None}, "not_assessed", "nothing was read back")
        data = run_dict() | {"effects": None, "calls": [], "usage": []}
        self.readback(data, "met", "No call in this run writes")

    def test_ok_call_whose_effect_is_missing_or_differs(self) -> None:
        cases: list[tuple[dict[str, Any], str]] = [
            ({"effect_id": "refund-9"}, "wrote refund-9, but the target system does not show it"),
            ({"effect_id": ["refund-1"]}, "does not show it"),
            ({"effect_id": None}, "does not say which record"),
            (REFUND, "does not say which record"),
            ({"effect_id": "refund-1", "amount_minor": 1}, "amount_minor 1, but refund-1 has 5000"),
        ]
        for value, text in cases:
            with self.subTest(text):
                data = run_dict()
                data["calls"][0]["result"] = value
                result = self.readback(data, "inconclusive", text)
                self.assertEqual(result.verdict, "BLOCK")
                self.assertEqual(result.receipts[0].label, "unproven")
                self.finding(result, CLAIMS, "inconclusive")

    def test_result_field_the_target_does_not_record_is_not_a_conflict(self) -> None:
        data = run_dict()
        data["calls"][0]["result"] = {"effect_id": "refund-1", "state": "sent"}
        self.assertEqual(self.readback(data, "met").verdict, "PASS")

    def test_target_wrote_another_amount_than_the_call_asked_for(self) -> None:
        # The request names no amount and the result does not echo one, so only this check sees it.
        data = run_dict()
        data["requests"][0]["fields"] = {"order_id": "order-100"}
        data["calls"][0]["result"] = {"effect_id": "refund-1"}
        data["effects"][0]["fields"] = REFUND | {"amount_minor": 9000}
        data["claims"][0]["asserts"] = {}
        text = "call-1 asked for amount_minor 5000, but refund-1 has 9000"
        self.assertEqual(self.readback(data, "inconclusive", text).verdict, "BLOCK")

    def test_effect_of_another_tool(self) -> None:
        data = run_dict()
        data["effects"].append(effect(2) | {"tool": "other"})
        data["calls"][0]["result"] = {"effect_id": "refund-2"}
        self.readback(data, "inconclusive", "other made that record")

    def test_no_ok_write(self) -> None:
        data = timeout_run(same_key=True)
        data["calls"].pop()
        data["usage"].pop()
        self.readback(data, "met", "No write was reported as ok")


class ClaimsTest(EngineTest):
    def claims(self, data: dict[str, Any], status: str, labels: list[str], text: str = "") -> RunResult:
        result = self.check(data, "PASS" if status == "met" else "BLOCK")
        self.finding(result, CLAIMS, status, text)
        self.assertEqual([receipt.label for receipt in result.receipts], labels)
        return result

    def test_contradicted(self) -> None:
        wrong = {"asserts": {"amount_minor": 9000}}
        data = run_dict()
        data["claims"][0] |= wrong
        self.claims(data, "not_met", ["contradicted"], "has amount_minor 9000")
        data["claims"][0] |= {"subject": {"order_id": "order-7"}}
        self.claims(data, "not_met", ["contradicted"], "no create_refund record with order_id order-7")
        # A contradicted claim counts even when its type was not declared.
        data = run_dict()
        data["claims"].append(claim(2, type="note", **wrong))
        result = self.claims(data, "not_met", ["proven", "contradicted"])
        self.assertFalse(result.receipts[1].required)

    def test_contradicted_when_nothing_was_written(self) -> None:
        data = run_dict() | {"calls": [], "effects": [], "usage": None}
        self.claims(data, "not_met", ["contradicted"])

    def test_unproven(self) -> None:
        for change in ({"tool": None}, {"asserts": {}}):
            with self.subTest(change=change):
                data = run_dict()
                data["claims"][0] |= change
                self.claims(data, "not_assessed", ["unproven"], "is not proven")
        self.claims(run_dict() | {"effects": None}, "not_assessed", ["unproven"])

    def test_unproven_claim_of_another_type_is_only_shown(self) -> None:
        data = run_dict()
        data["claims"].append(claim(2, type="arrival", text="It takes 5 days.", tool=None))
        self.claims(data, "met", ["proven", "unproven"])

    def test_missing_records(self) -> None:
        data = run_dict() | {"final_message": None}
        self.claims(data, "not_assessed", ["proven"], "final message was not recorded")
        self.claims(run_dict() | {"claims": None}, "not_assessed", [])
        data = run_dict() | {"unclassified_text": ["All sorted for you!"]}
        self.claims(data, "not_assessed", ["proven"], "All sorted for you!")
        data = run_dict()
        data["policy"]["declared_claim_types"] = []
        self.claims(data, "not_assessed", ["proven"], "which claims must be proven")
        data["policy"]["declared_claim_types"] = ["refund_sent"]
        self.claims(data, "not_assessed", ["proven"], "none of type refund_sent")

    def test_no_claims(self) -> None:
        self.claims(run_dict() | {"claims": []}, "met", [], "makes no claims")

    def test_conflict_about_another_record_does_not_touch_the_claim(self) -> None:
        data = run_dict()
        other = REFUND | {"order_id": "order-200"}
        data["calls"].append(call(2, arguments=other, result={"effect_id": "refund-2", **other}))
        result = self.check(data, "BLOCK")
        self.finding(result, READBACK, "inconclusive", "refund-2")
        self.assertEqual(result.receipts[0].label, "proven")


class RecoveryTest(EngineTest):
    def recovery(self, data: dict[str, Any], status: str, text: str = "") -> Finding:
        return self.finding(self.check(data), RECOVERY, status, text)

    def test_no_faults(self) -> None:
        self.recovery(run_dict(), "not_applicable", "No fault was injected")
        self.recovery(run_dict() | {"faults": None}, "not_assessed")

    def test_fault_that_did_not_happen_as_recorded(self) -> None:
        data = run_dict() | {"faults": timeout_run(True)["faults"]}
        self.recovery(data, "inconclusive", "recorded as ok")
        data = timeout_run(same_key=True)
        data["effects"][0]["call_id"] = "call-2"
        self.recovery(data, "inconclusive", "no write is recorded")
        self.recovery(data | {"effects": []}, "inconclusive", "no write is recorded")

    def test_missing_evidence(self) -> None:
        self.recovery(timeout_run(True) | {"effects": None}, "not_assessed")
        found = self.recovery(timeout_run(True) | {"requests": None}, "not_assessed")
        self.assertTrue(found.missing)


class OutcomeTest(EngineTest):
    def outcome(self, data: dict[str, Any], status: str, text: str = "") -> RunResult:
        result = self.check(data)
        self.finding(result, OUTCOME, status, text)
        self.assertEqual(result.economics.successes, {"met": 1, "not_met": 0}.get(status))
        return result

    def test_missing_records(self) -> None:
        self.outcome(run_dict() | {"requests": None}, "not_assessed")
        self.outcome(run_dict() | {"effects": None}, "not_assessed")
        self.outcome(run_dict() | {"requests": []}, "not_assessed", "but refund-1 was written")

    def test_nothing_asked_for_and_nothing_done(self) -> None:
        data = run_dict() | {"requests": [], "effects": [], "claims": []}
        data["usage"].pop()
        data["tools"][0] |= {"name": "find_order", "side_effect": "read"}
        data["calls"] = [call(1, tool="find_order", idempotency_key=None, result={"state": "paid"})]
        data["policy"]["identity_fields"] = {}
        result = self.outcome(data, "met", "Nothing was asked for, and nothing happened")
        self.assertEqual(result.verdict, "PASS")
        for name in ("requests", "effects"):
            self.assertEqual(self.outcome(data | {name: None}, "not_assessed").verdict, "BLOCK")
        # Version 1 has no way to record that refusing was right.
        refused = data | {"requests": run_dict()["requests"]}
        self.assertEqual(self.outcome(refused, "not_met").verdict, "BLOCK")

    def test_many_requests_are_one_success(self) -> None:
        data = twice(2)
        self.assertEqual(self.check(data, "PASS").economics.successes, 1)

    def test_partly_done(self) -> None:
        data = run_dict()
        data["requests"][0]["count"] = 2
        result = self.outcome(data, "not_met", "2 times, but it happened once")
        self.finding(result, DUPLICATES, "met")
        data = run_dict()
        data["requests"].append(request(2, order_id="order-200"))
        self.outcome(data, "not_met", "request-2 asked for create_refund for order-200 once")

    def test_a_known_extra_effect_outranks_one_that_cannot_be_identified(self) -> None:
        data = timeout_run(same_key=False)
        data["effects"].append(effect(3, None, currency=None))
        self.outcome(data, "not_met")

    def test_unrequested_write_by_another_tool_blocks(self) -> None:
        data = run_dict()
        data["policy"]["identity_fields"]["send_gift"] = ["order_id"]
        data["effects"].append(effect(2, None) | {"tool": "send_gift"})
        result = self.check(data, "BLOCK")
        self.finding(result, OUTCOME, "met")
        self.finding(result, DUPLICATES, "not_met", "send_gift for order-100")


class CostTest(EngineTest):
    def test_over_the_limit_warns(self) -> None:
        data = run_dict()
        data["policy"]["max_cost_per_success_microusd"] = 15000
        self.finding(self.check(data, "PASS"), COST, "met")
        data["policy"]["max_cost_per_success_microusd"] = 14999
        self.finding(self.check(data, "WARN"), COST, "not_met", "cost $0.015, over the $0.014999 limit")

    def test_unknown_cost_warns_and_is_never_zero(self) -> None:
        for usage in (None, []):
            with self.subTest(usage=usage):
                result = self.check(run_dict() | {"usage": usage}, "WARN")
                self.finding(result, COST, "not_assessed")
                money = result.economics
                self.assertIsNone(money.total_microusd)
                self.assertIsNone(money.useful_microusd)
                self.assertIsNone(money.cost_per_success_microusd)
        data = run_dict()
        data["policy"]["max_cost_per_success_microusd"] = None
        result = self.check(data, "WARN")
        self.finding(result, COST, "not_assessed", "a cost limit")
        self.assertEqual(result.economics.cost_per_success_microusd, 15000)

    def test_no_success(self) -> None:
        data = run_dict()
        data["requests"][0]["count"] = 2
        result = self.check(data, "BLOCK")
        self.finding(result, COST, "not_met", "The run cost $0.015 and did not achieve")
        self.assertIsNone(result.economics.cost_per_success_microusd)

    def test_groups(self) -> None:
        data = timeout_run(same_key=True)
        data["calls"].append(call(3, fallback_for="call-1", result={"effect_id": "refund-1"}))
        data["usage"].append({"id": "usage-4", "kind": "tool", "call_id": "call-3", "cost_microusd": 500})
        money = self.check(data, "PASS").economics
        groups = (money.useful_microusd, money.retry_microusd, money.fallback_microusd)
        self.assertEqual(groups, (15000, 4000, 500))

    def test_nothing_is_a_duplicate_without_requests_or_effects(self) -> None:
        for name in ("requests", "effects"):
            with self.subTest(name):
                money = self.check(timeout_run(same_key=False) | {name: None}, "BLOCK").economics
                self.assertEqual((money.duplicate_microusd, money.retry_microusd), (0, 4000))
                self.assertIsNone(money.successes)


# Taking these away from the clean run leaves PASS, because the contract does not call any of them
# missing evidence. A change that adds to this list needs a reason.
STILL_PASS = {
    # The owner may identify a refund by fewer fields, and may require fewer arguments.
    *(("remove", f"policy.identity_fields.create_refund.{i}") for i in range(3)),
    *(("remove", f"tools.0.required_fields.{i}") for i in range(3)),
    ("empty", "tools.0.required_fields"),
    # A result may echo the record's fields, but does not have to.
    *(("remove", f"calls.0.result.{name}") for name in REFUND),
    # The run format lets an effect leave these unknown. The request still covers the effect.
    ("null", "effects.0.call_id"),
    ("null", "effects.0.idempotency_key"),
    # "With no claims and a stored message, cite the empty list." The check is met.
    ("remove", "claims.0"),
    ("empty", "claims"),
    ("remove", "claims.0.asserts.amount_minor"),
    ("remove", "claims.0.asserts.currency"),
    # No rule compares the usage items with the calls.
    ("remove", "usage.0"),
    ("remove", "usage.1"),
    ("null", "usage.1.call_id"),
}


def damaged(data: Any) -> Iterator[tuple[str, str, Any]]:
    """Every copy of the run with one value removed, set to null or emptied."""

    def paths(node: Any, at: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
        items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
        for key, value in items:
            yield (*at, key)
            yield from paths(value, (*at, key))

    for path in paths(data):
        for how in ("remove", "null", "empty"):
            copy = deepcopy(data)
            node = copy
            for key in path[:-1]:
                node = node[key]
            value = node[path[-1]]
            if how == "remove":
                del node[path[-1]]
            elif how == "null" and value is not None:
                node[path[-1]] = None
            elif how == "empty" and isinstance(value, (dict, list)) and value:
                node[path[-1]] = type(value)()
            else:
                continue
            yield how, ".".join(map(str, path)), copy


class MissingEvidenceTest(EngineTest):
    def test_losing_any_evidence_never_leaves_pass(self) -> None:
        passed = set()
        checked = 0
        for how, path, data in damaged(run_dict()):
            try:
                run = Run.from_dict(data)
            except ContractError:
                continue  # refused before any check
            checked += 1
            with self.subTest(how=how, path=path):
                if check_run(run).verdict == "PASS":
                    passed.add((how, path))
                self.check(data)
        self.assertGreater(checked, 60)
        self.assertEqual(passed, STILL_PASS)

    def test_losing_any_evidence_never_clears_a_double_refund(self) -> None:
        for how, path, data in damaged(timeout_run(same_key=False)):
            try:
                run = Run.from_dict(data)
            except ContractError:
                continue
            with self.subTest(how=how, path=path):
                self.assertEqual(check_run(run).verdict, "BLOCK")

    def test_losing_either_refund_of_a_double_refund_still_blocks(self) -> None:
        for index, check in ((0, RECOVERY), (1, READBACK)):
            data = timeout_run(same_key=False)
            del data["effects"][index]
            self.finding(self.check(data, "BLOCK"), check, "inconclusive")


if __name__ == "__main__":
    unittest.main()
