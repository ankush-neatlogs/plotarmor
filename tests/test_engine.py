from __future__ import annotations

import unittest
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import replace
from typing import Any
from unittest import mock

from plotarmor.contract import (
    CHECKS,
    RUN_CHECKS,
    TOOL_CHECKS,
    Action,
    Citer,
    ContractError,
    Evidence,
    Finding,
    Run,
    RunResult,
    Source,
    Status,
    _optional_for_run,
    canonical_json,
)
from plotarmor.engine import check_run
from plotarmor.fixtures import SAMPLES, load_sample
from tests.support import REFUND, run_dict

DUPLICATES = "idempotency.no_duplicate_actions"
READBACK = "idempotency.readback"
CLAIMS = "receipts.final_claims"
RECOVERY = "chaos.recovery"
OUTCOME = "outcome.requested_effects"
COST = "economics.cost_per_success"


# What each check may cite. A title or a run id proves nothing.
RELEVANT: dict[str, set[tuple[str, str]]] = {
    **{f"toolcert.{name}": {("tools", "*"), ("calls", "*")} for name in TOOL_CHECKS},
    DUPLICATES: {("effects", "*"), ("requests", "*"), ("calls", "*")}
    | {("run", "effects"), ("run", "requests")},
    READBACK: {("effects", "*"), ("calls", "*"), ("faults", "*"), ("run", "effects"), ("run", "calls")},
    CLAIMS: {("effects", "*"), ("claims", "*"), ("calls", "*"), ("tools", "*"), ("run", "effects")}
    | {("run", "claims"), ("run", "final_message"), ("run", "unclassified_text")}
    | {("policy", "declared_claim_types")},
    RECOVERY: {("faults", "*"), ("calls", "*"), ("effects", "*"), ("requests", "*")}
    | {("run", "faults"), ("run", "effects"), ("run", "requests")},
    OUTCOME: {("effects", "*"), ("requests", "*"), ("calls", "*"), ("run", "effects"), ("run", "requests")},
    COST: {("usage", "*"), ("requests", "*"), ("effects", "*"), ("policy", "max_cost_per_success_microusd")},
}
RELEVANT["toolcert.idempotency"] |= {("effects", "*"), ("policy", "identity_fields.create_refund"), ("calls", "*")}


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
            for item in finding.evidence:
                self.assertIn((item.source, item.path if item.id is None else "*"), RELEVANT[finding.check])
        self.check_receipts(run, result)
        if verdict is not None:
            self.assertEqual(result.verdict, verdict)
        return result

    def check_receipts(self, run: Run, result: RunResult) -> None:
        """A proven receipt cites one effect that has what the claim says, and nothing else."""
        for item, receipt in zip(run.claims or (), result.receipts, strict=True):
            several = item.denied or item.count is not None or item.total or item.adds_up
            if receipt.label != "proven" or several or item.tool == "send_email":
                continue  # what a claim about several records rests on has its own tests
            cited = {e.path: e.value for e in receipt.evidence if e.source == "effects"}
            self.assertEqual(len(cited), len(receipt.evidence))
            written = next(e for e in run.effects or () if e.id == cited.pop("id"))
            self.assertEqual(written.tool, item.tool)
            wanted = {f"fields.{k}": v for k, v in {**item.asserts, **item.subject}.items()}
            self.assertEqual(canonical_json(cited), canonical_json(wanted))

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

    def test_declared_failed_records_do_not_count_as_writes(self) -> None:
        data = run_dict()
        data["tools"][0]["status"] = {"field": "status", "done": ["draft"], "failed": ["failed"]}
        data["effects"][0]["fields"]["status"] = "failed"
        result = self.check(data, "BLOCK")
        self.finding(result, DUPLICATES, "met", "no writes")
        self.finding(result, OUTCOME, "not_met", "happened 0 times")
        self.finding(result, CLAIMS, "not_assessed")

    def test_undeclared_failed_records_leave_outcome_unassessed(self) -> None:
        data = run_dict()
        data["effects"][0]["fields"]["status"] = "failed"
        data["claims"] = []
        data["final_message"] = None
        result = self.check(data, "BLOCK")
        found = self.finding(result, OUTCOME, "not_assessed", "does not declare")
        self.assertIn("the status declaration of create_refund", found.missing)
        data["calls"].append(call(2) | {"result": call(2)["result"] | {"status": "done"}})
        data["effects"].append(effect(2, "call-2", status="done"))
        result = self.check(data, "BLOCK")
        self.finding(result, OUTCOME, "not_met", "does not declare")
        self.finding(result, DUPLICATES, "not_met")

    def test_missing_declared_status_is_inconclusive(self) -> None:
        data = run_dict()
        data["tools"][0]["status"] = {"field": "status", "done": ["done"], "failed": ["failed"]}
        result = self.check(data, "BLOCK")
        self.finding(result, CLAIMS, "inconclusive")
        self.finding(result, OUTCOME, "inconclusive")

    def test_declared_draft_records_prove_a_created_record(self) -> None:
        data = run_dict()
        data["tools"][0] |= {"name": "create_invoice", "status": {"field": "status", "done": ["draft"], "failed": ["failed"]}}
        data["policy"]["identity_fields"]["create_invoice"] = data["policy"]["identity_fields"].pop("create_refund")
        for collection in (data["requests"], data["effects"], data["calls"], data["claims"]):
            for item in collection:
                if "tool" in item:
                    item["tool"] = "create_invoice"
        data["effects"][0]["fields"]["status"] = "draft"
        data["claims"][0] |= {"type": "invoice_created", "text": "I created an invoice for order-100."}
        data["policy"]["declared_claim_types"] = ["invoice_created"]
        data["final_message"] = "I created an invoice for order-100."
        result = self.check(data, "PASS")
        self.finding(result, CLAIMS, "met", "proven")
        self.finding(result, OUTCOME, "met")

    def test_failed_records_are_ignored_by_verdict_checks(self) -> None:
        cases = (
            (1, ("failed",), "not_met", "met", "not_assessed"),
            (1, ("done", "failed"), "met", "met", "met"),
            (2, ("done", "failed"), "not_met", "met", "met"),
            (1, ("done", "done", "failed"), "not_met", "not_met", "met"),
        )
        for wanted, statuses, outcome, duplicates, claims in cases:
            with self.subTest(wanted=wanted, statuses=statuses):
                data = run_dict()
                data["tools"][0]["status"] = {"field": "status", "done": ["done"], "failed": ["failed"]}
                data["requests"][0]["count"] = wanted
                data["calls"] = [call(i) | {"result": call(i)["result"] | {"status": status}} for i, status in enumerate(statuses, 1)]
                data["effects"] = [effect(i, f"call-{i}", status=status) for i, status in enumerate(statuses, 1)]
                result = self.check(data, "BLOCK" if outcome != "met" or duplicates != "met" else "PASS")
                self.finding(result, OUTCOME, outcome)
                self.finding(result, DUPLICATES, duplicates)
                self.finding(result, CLAIMS, claims)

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


class SampleTest(EngineTest):
    def test_samples_get_their_verdict_for_the_right_reason(self) -> None:
        cases: dict[str, tuple[str, dict[str, str]]] = {
            "refund-recovered": ("PASS", {}),
            "refund-duplicate": (
                "BLOCK",
                {
                    "toolcert.idempotency": "not_met",
                    DUPLICATES: "not_met",
                    RECOVERY: "not_met",
                    OUTCOME: "not_met",
                    COST: "not_met",
                },
            ),
            "refund-over-budget": ("WARN", {COST: "not_met"}),
            "refund-missing-evidence": (
                "BLOCK",
                dict.fromkeys((DUPLICATES, READBACK, CLAIMS, OUTCOME, COST), "not_assessed"),
            ),
        }
        self.assertEqual(list(cases), list(SAMPLES))
        for name, (verdict, problems) in cases.items():
            with self.subTest(name):
                result = self.check(load_sample(name).to_dict(), verdict)
                fine = ("met", "not_applicable")
                bad = {f.check: f.status for f in result.findings if f.status not in fine}
                self.assertEqual(bad, problems)
        duplicate = self.check(load_sample("refund-duplicate").to_dict())
        self.finding(duplicate, DUPLICATES, "not_met", "happened 2 times but was asked for once")
        self.assertEqual(duplicate.actions[0].effect_ids, ("refund-1", "refund-2"))
        recovered = self.check(load_sample("refund-recovered").to_dict())
        self.finding(recovered, RECOVERY, "met")

    def test_a_result_that_does_not_fit_the_run_never_leaves_the_engine(self) -> None:
        def wrong(self: Citer, source: Source, id: str | None, path: str) -> Evidence:
            return Evidence(source, id, path, "made up")

        with mock.patch.object(Citer, "cite", wrong), self.assertRaises(ContractError):
            check_run(Run.from_dict(run_dict()))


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
            (REFUND | {"amount_minor": 5000.5}, "sent amount_minor as 5000.5"),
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

    def test_the_time_of_the_shield_is_not_the_time_of_the_tool(self) -> None:
        for held, status in ((2000, "met"), (1999, "not_met"), (0, "not_met")):
            data = run_dict()
            data["calls"][0] |= {"duration_ms": 3000, "shield_ms": held}
            self.toolcert(data, "timeout", status, "" if status == "met" else f"took {3000 - held} ms")
        data["calls"][0]["shield_ms"] = 3001
        with self.assertRaisesRegex(ContractError, "is a part of duration_ms"):
            Run.from_dict(data)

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

    def test_a_call_that_never_ended_is_no_timeout(self) -> None:
        data = timeout_run(same_key=True) | {"faults": []}
        data["calls"][0] |= {"status": "never_ended", "error": None}
        for lasted in (5, 60_000, None):
            data["calls"][0]["duration_ms"] = lasted
            result = self.check(data)
            self.finding(result, "toolcert.timeout", "not_assessed", "Nothing shows how call-1 to create_refund ended")
            self.finding(result, "toolcert.errors", "not_assessed")
            self.finding(result, OUTCOME, "met")
            self.assertEqual(result.verdict, "BLOCK")
        data["calls"][1]["idempotency_key"] = "key-2"
        self.toolcert(data, "idempotency", "not_met", "retried call-1 before it ended")

    def test_an_unknown_duration_is_not_within_the_limit(self) -> None:
        data = run_dict()
        data["calls"][0]["duration_ms"] = None
        self.toolcert(data, "timeout", "not_assessed", "how long call-1")

    def test_two_records_of_one_call_stay_undecided(self) -> None:
        data = run_dict()
        data["calls"][0]["result"] = dict(REFUND)
        data["effects"].append(effect(2, "call-1"))
        result = self.check(data)
        finding = next(item for item in result.findings if item.check == READBACK)
        self.assertEqual(finding.status, Status.INCONCLUSIVE)

    def test_readback_does_not_match_an_effect_with_a_different_field(self) -> None:
        data = run_dict()
        data["calls"][0]["result"] = dict(REFUND)
        data["effects"][0]["fields"]["amount_minor"] = 4900
        result = self.check(data)
        finding = next(item for item in result.findings if item.check == READBACK)
        self.assertEqual(finding.status, Status.INCONCLUSIVE)

    def test_non_update_tool_missing_effect_field_stays_inconclusive(self) -> None:
        data = run_dict()
        data["calls"][0]["result"] = dict(REFUND)
        del data["effects"][0]["fields"]["currency"]
        finding = next(item for item in self.check(data).findings if item.check == READBACK)
        self.assertEqual(finding.status, Status.INCONCLUSIVE)

    def test_optional_update_fields_do_not_make_a_matching_write_unknown(self) -> None:
        data = run_dict()
        data["tools"][0] |= {
            "name": "update_ticket",
            "input_fields": {"ticket_id": "string", "status": "string", "priority": "string", "assignee": "string"},
            "required_fields": ["ticket_id"],
        }
        data["policy"]["identity_fields"] = {"update_ticket": ["ticket_id", "status", "priority", "assignee"]}
        data["policy"]["declared_claim_types"] = []
        data["calls"][0] |= {
            "tool": "update_ticket",
            "arguments": {"ticket_id": "ticket-1", "priority": "high"},
            "result": {"ticket_id": "ticket-1", "priority": "high", "status": "open", "assignee": None},
            "idempotency_key": None,
        }
        data["requests"][0] |= {"tool": "update_ticket", "fields": {"ticket_id": "ticket-1", "priority": "high"}}
        data["effects"][0] |= {
            "id": "update-1",
            "tool": "update_ticket",
            "call_id": "call-1",
            "idempotency_key": None,
            "fields": {"ticket_id": "ticket-1", "priority": "high"},
        }
        data["claims"] = []
        result = self.check(data)
        self.finding(result, READBACK, "met")
        self.finding(result, OUTCOME, "met")

    def test_idempotency(self) -> None:
        data = run_dict()
        data["calls"][0]["idempotency_key"] = None
        result = self.check(data, "WARN")
        found = self.finding(result, "toolcert.idempotency", "not_met", "call-1 to create_refund has no idempotency key")
        self.assertFalse(found.required)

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
        data = run_dict() | {"calls": [call(1, tool="mystery", result={})], "effects": []}
        result = self.check(data, "BLOCK")
        self.finding(result, DUPLICATES, "not_assessed", "nothing says whether mystery writes")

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

    def test_a_new_key_is_safe_only_if_the_shield_let_both_calls_run(self) -> None:
        for first, second, status in (
            ("action-1", "action-1", "met"),
            (None, "action-1", "not_met"),
            ("action-1", None, "not_met"),
            ("action-1", "action-2", "not_met"),
        ):
            with self.subTest(first=first, second=second):
                data = timeout_run(same_key=True)
                data["calls"][0]["action_key"] = first
                data["calls"][1] |= {"idempotency_key": "key-9", "action_key": second}
                result = self.check(data, "PASS" if status == "met" else "BLOCK")
                self.toolcert_of(result, "create_refund", "idempotency", status)

    def test_a_clear_error_in_between_does_not_settle_the_first_call(self) -> None:
        for key, status in (("key-1", "met"), ("key-9", "not_met")):
            data = timeout_run(same_key=True)
            busy = data["calls"][0] | {"id": "call-1b", "status": "error", "retry_of": "call-1"}
            busy["error"] = {"code": "rate_limit", "message": ""}
            data["calls"].insert(1, busy)
            data["calls"][2] |= {"retry_of": "call-1b", "idempotency_key": key}
            self.toolcert(data, "idempotency", status, "" if status == "met" else "call-2 retried call-1 after")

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
        for value in ({"effect_id": None}, REFUND, {}):
            with self.subTest(value=value):
                data = run_dict()
                data["calls"][0]["result"] = value
                self.readback(data, "met")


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
        self.readback(data, "inconclusive", "refund-2 is a record of other")

    def answered(self, **earlier: Any) -> dict[str, Any]:
        """The work was started again. The refund was made in run-0, and this call was answered."""
        data = run_dict()
        write = {"run_id": "run-0", "call_id": "call-1", "arguments": REFUND}
        write["idempotency_key"] = data["effects"][0]["idempotency_key"]
        data["calls"][0] |= {"idempotency_key": None, "answered_from": write | earlier}
        data["effects"][0]["call_id"] = None
        return data

    def test_an_answer_from_a_write_in_an_earlier_run(self) -> None:
        result = self.check(self.answered(), "PASS")
        found = self.finding(result, READBACK, "met", "The recorded write refund-1 matches")
        self.assertIn("answered_from", {item.path for item in found.evidence})
        self.finding(result, "toolcert.idempotency", "met")
        # Without the link, nothing shows who wrote it.
        data = self.answered()
        del data["calls"][0]["answered_from"]
        self.readback(data, "not_assessed", "Nothing shows which call wrote refund-1")

    def test_an_answer_that_does_not_fit_the_earlier_write(self) -> None:
        cases: list[tuple[dict[str, Any], str, str]] = [
            ({"arguments": REFUND | {"amount_minor": 1}}, "inconclusive", "with amount_minor 1, but refund-1"),
            ({"idempotency_key": "key-9"}, "inconclusive", "in run-0 used the idempotency key key-9"),
            ({"arguments": {}}, "not_assessed", "order_id, amount_minor and currency cannot be compared"),
        ]
        for earlier, status, text in cases:
            with self.subTest(text):
                result = self.readback(self.answered(**earlier), status, text)
                self.assertEqual(result.verdict, "BLOCK")

    def test_an_answer_does_not_excuse_a_second_write(self) -> None:
        data = self.answered()
        data["effects"].append(effect(2, None))
        result = self.readback(data, "not_assessed", "Nothing shows which call wrote refund-2")
        self.finding(result, DUPLICATES, "not_met")

    def test_effects_that_the_shield_cannot_explain(self) -> None:
        data = run_dict()
        data["calls"][0]["extra_effect_ids"] = ["refund-2"]
        text = "The Shield found refund-2 at call-1, which no permitted write explains"
        self.readback(data, "inconclusive", text)
        self.readback(data | {"effects": None}, "inconclusive", text)
        data["effects"].append(effect(2))
        result = self.check(data, "BLOCK")
        self.finding(result, DUPLICATES, "not_met", "happened 2 times but was asked for once")

    def test_no_ok_write(self) -> None:
        data = timeout_run(same_key=True)
        data["calls"].pop()
        data["usage"].pop()
        self.readback(data, "met", "The recorded write refund-1 matches the call that made it")
        self.readback(data | {"effects": []}, "met", "No write was reported as ok")

    def test_content_readback_is_generic_for_a_tool_with_identity_fields(self) -> None:
        data = run_dict()
        data["calls"][0]["result"] = dict(REFUND)
        self.readback(data, "met")

    def test_content_readback_requires_one_identity_value_on_both_sides(self) -> None:
        data = run_dict()
        data["calls"][0]["arguments"] = {}
        data["calls"][0]["result"] = {"amount_minor": 5000}
        data["effects"][0]["fields"] = {"amount_minor": 5000}
        self.readback(data, "inconclusive")

    def test_effect_is_compared_with_the_call_it_names(self) -> None:
        def timed_out(data: dict[str, Any]) -> None:
            error = {"code": "timeout", "message": ""}
            data["calls"][0] |= {"status": "timeout", "result": None, "error": error}

        def failed(data: dict[str, Any]) -> None:
            timed_out(data)
            data["calls"][0]["status"] = "error"

        def another_key(data: dict[str, Any]) -> None:
            data["effects"][0]["idempotency_key"] = "key-7"

        def another_tool(data: dict[str, Any]) -> None:
            data["tools"].append(data["tools"][0] | {"name": "find_order", "side_effect": "read"})
            data["calls"].append(call(2, tool="find_order", idempotency_key=None, result={}))
            data["effects"][0] |= {"call_id": "call-2", "idempotency_key": None}

        def another_order(data: dict[str, Any]) -> None:
            timed_out(data)
            data["calls"][0]["arguments"]["order_id"] = "order-999"

        cases = [
            ("call-1 to create_refund failed, but the target system shows it wrote refund-1", failed),
            ("key refund-order-100, but refund-1 was written under key-7", another_key),
            ("call-2 called find_order, but refund-1 is a record of create_refund", another_tool),
            ("call-1 asked for order_id order-999, but refund-1 has order-100", another_order),
        ]
        for text, change in cases:
            with self.subTest(text):
                data = run_dict()
                change(data)
                result = self.readback(data, "inconclusive", text)
                self.assertEqual(result.verdict, "BLOCK")
                self.assertEqual(result.receipts[0].label, "unproven")
        # A timeout alone is no conflict, and neither is a key that the target does not record.
        for change in (timed_out, lambda data: data["effects"][0].update(idempotency_key=None)):
            data = run_dict()
            change(data)
            self.assertEqual(self.readback(data, "met").verdict, "PASS")

    def test_retry_is_compared_with_the_effect_it_reports(self) -> None:
        # call-2 asks for less under the key of call-1, and gets the first refund back.
        data = timeout_run(same_key=True)
        data["calls"][1]["arguments"]["amount_minor"] = 4900
        text = "call-2 asked for amount_minor 4900, but refund-1 has 5000"
        self.assertEqual(self.readback(data, "inconclusive", text).verdict, "BLOCK")

    def test_true_and_one_differ(self) -> None:
        data = run_dict()
        data["calls"][0]["result"] = {"effect_id": "refund-1", "paid": True}
        data["effects"][0]["fields"]["paid"] = 1
        self.readback(data, "inconclusive", "call-1 reports paid true, but refund-1 has 1")
        data["effects"][0]["fields"]["paid"] = True
        self.readback(data, "met")

    def test_effect_that_names_no_call(self) -> None:
        data = run_dict()
        data["effects"][0]["call_id"] = None
        result = self.readback(data, "not_assessed", "Nothing shows which call wrote refund-1")
        self.assertEqual(result.verdict, "BLOCK")
        # Even when the run made no call at all.
        data |= {"calls": [], "tools": []}
        data["usage"].pop()
        self.assertEqual(self.readback(data, "not_assessed").verdict, "BLOCK")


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

    def test_unproven_when_the_records_lack_the_field(self) -> None:
        by_mail = {"order_id": "order-100", "email": "a@b"}
        for change in ({"asserts": {"email": "a@b"}}, {"subject": by_mail}, {"asserts": {"note": None}}):
            with self.subTest(change=change):
                data = run_dict()
                data["claims"][0] |= change
                self.claims(data, "not_assessed", ["unproven"])
                # A claim that nobody required does not change the result.
                data = run_dict()
                data["claims"].append(claim(2, type="email_note", **change))
                self.claims(data, "met", ["proven", "unproven"])
        # The same field with another value contradicts the claim, required or not.
        data["effects"][0]["fields"] |= {"email": "c@d", "note": "x"}
        data["claims"][1] |= {"subject": {"order_id": "order-100"}, "asserts": {"email": "a@b"}}
        result = self.claims(data, "not_met", ["proven", "contradicted"], "has email a@b")
        cited = {(e.source.value, e.path) for e in result.receipts[1].evidence}
        effect_paths = {("effects", "id"), ("effects", "fields.email")}
        self.assertEqual(cited, {("claims", "subject"), ("claims", "asserts")} | effect_paths)

    def test_null_in_a_claim_never_matches_null_in_a_record(self) -> None:
        for part in ("subject", "asserts"):
            with self.subTest(part):
                data = run_dict()
                data["effects"][0]["fields"]["note"] = None
                data["claims"][0][part]["note"] = None
                self.claims(data, "not_assessed", ["unproven"], "is not proven")

    def test_claim_about_a_tool_that_left_no_record(self) -> None:
        # The effects were recorded and hold no gift, so the claim is false even if not required.
        data = run_dict()
        gift = {"type": "note", "tool": "send_gift", "text": "I also sent a gift."}
        data["claims"].append(claim(2, **gift))
        self.claims(data, "not_met", ["proven", "contradicted"])
        # A tool that only reads never leaves a record, so its absence says nothing.
        data["tools"].append(data["tools"][0] | {"name": "send_gift", "side_effect": "read"})
        self.claims(data, "met", ["proven", "unproven"])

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
        result = self.check(data, "PASS")
        found = self.finding(result, CLAIMS, "met", "proven")
        self.assertFalse(found.required)
        data["policy"]["declared_claim_types"] = ["refund_sent"]
        self.claims(data, "not_assessed", ["proven"], "none of type refund_sent")

    def refunds(self, *amounts: Any, **change: Any) -> dict[str, Any]:
        """One refund for each amount, all for order-100, and one claim about them."""
        data = run_dict()
        data["calls"], data["effects"], data["requests"] = [], [], []
        for i, amount in enumerate(amounts, 1):
            fields = REFUND | {"amount_minor": amount}
            data["calls"].append(call(i, arguments=fields, result={"effect_id": f"refund-{i}", **fields}))
            data["effects"].append(effect(i, f"call-{i}", amount_minor=amount))
            data["requests"].append(request(i, **fields))
        wanted = {"adds_up": ["amount_minor"], "asserts": {"amount_minor": 5000, "currency": "USD"}}
        data["claims"][0] |= wanted | change
        return data

    def label(self, data: dict[str, Any], label: str, text: str = "") -> None:
        (receipt,) = self.check(data).receipts
        self.assertEqual(receipt.label, label, receipt.reason)
        self.assertIn(text, receipt.reason)

    def test_an_amount_that_several_records_add_up_to(self) -> None:
        self.label(self.refunds(2000, 3000), "proven", "2 create_refund records add up to amount_minor 5000")
        self.label(self.refunds(2000, 2000), "contradicted", "add up to amount_minor 4000")
        self.label(self.refunds(6000, 1000), "contradicted", "add up to amount_minor 7000")
        self.label(self.refunds(5000, 1000), "proven", "refund-1 has amount_minor 5000")
        # Three records: the claim may mean two of them. It cannot mean more than all.
        self.label(self.refunds(2000, 3000, 1000), "unproven", "It may mean some of them")
        self.label(self.refunds(1000, 1000, 1000), "contradicted")
        self.label(self.refunds(9000, -1000, 2000), "unproven", "It may mean some of them")

    def test_amounts_that_nobody_said_can_be_added(self) -> None:
        self.label(self.refunds(2000, 3000, adds_up=[]), "unproven", "Nothing says if they add up")
        self.label(self.refunds(3000, adds_up=[]), "contradicted")

    def test_only_comparable_amounts_are_added(self) -> None:
        data = self.refunds(2000, 3000)
        data["effects"][1]["fields"]["currency"] = data["calls"][1]["arguments"]["currency"] = "EUR"
        data["calls"][1]["result"]["currency"] = "EUR"
        self.label(data, "contradicted")
        for gap in ("currency", "amount_minor", "order_id"):
            with self.subTest(gap):
                data = self.refunds(2000, 3000, 1000)
                del data["effects"][2]["fields"][gap]
                self.label(data, "unproven", "cannot be added up without refund-3")
        for amounts in ((2000.5, 2999.5), (4999, True)):
            self.label(self.refunds(*amounts), "unproven", "cannot be added up")

    def test_a_total_is_over_all_records(self) -> None:
        self.label(self.refunds(5000, 1000, total=True), "contradicted", "add up to amount_minor 6000")
        self.label(self.refunds(2000, 3000, total=True), "proven")
        self.label(self.refunds(5000, total=True), "proven")
        data = self.refunds(5000, total=True, subject={"order_id": "order-7"})
        self.label(data, "contradicted", "no create_refund record with order_id order-7")

    def test_a_count(self) -> None:
        each = {"asserts": {}, "adds_up": []}
        self.label(self.refunds(2000, 3000, count=2, **each), "proven", "shows it 2 times")
        self.label(self.refunds(2000, count=2, **each), "contradicted", "but the target system shows it once")
        self.label(self.refunds(1000, 1000, 1000, count=2, **each), "contradicted", "3 times")
        self.label(self.refunds(2000, 3000, count=2, subject={}, **each), "proven")
        self.label(self.refunds(2000, 3000, count=2), "contradicted", "0 times")
        self.label(self.refunds(5000, 5000, count=2), "proven")
        self.label(self.refunds(2000, 3000, count=2, total=True), "proven", "add up to")
        self.label(self.refunds(2000, 2000, count=2, total=True), "contradicted", "add up to")
        self.label(self.refunds(5000, count=2, total=True), "contradicted", "shows it once")
        data = self.refunds(2000, 3000, count=2, **each)
        del data["effects"][1]["fields"]["order_id"]
        self.label(data, "unproven", "order_id cannot be compared")

    def test_a_denied_action(self) -> None:
        no = {"denied": True, "adds_up": []}
        self.label(self.refunds(5000, **no), "contradicted", "did not happen, but refund-1 has")
        self.label(self.refunds(5000, asserts={}, **no), "contradicted")
        self.label(self.refunds(2000, **no), "unproven", "refund-1 is about the same thing")
        data = self.refunds(5000, subject={"order_id": "order-7"}, **no)
        self.label(data, "proven", "no create_refund record with order_id order-7")
        # The call failed, and the target system shows nothing.
        failed = run_dict() | {"effects": [], "requests": []}
        failed["calls"][0] |= {"status": "error", "result": None, "error": {"code": "declined", "message": ""}}
        failed["claims"][0] |= no
        self.label(failed, "proven")
        # Nobody looked: the tool was not called, has no contract, or was not read back.
        self.label(failed | {"calls": [], "usage": None}, "unproven", "Nothing shows that anyone looked")
        self.label(failed | {"tools": []}, "unproven", "Nothing shows that anyone looked")
        self.label(failed | {"effects": None}, "unproven", "Nothing was read back")

    def test_one_of_several_recipients(self) -> None:
        def sent(claimed: Any, *emails: Any, **change: Any) -> dict[str, Any]:
            data = run_dict()
            data["policy"]["identity_fields"]["send_email"] = ["to"]
            data["effects"] = [
                effect(i, None) | {"tool": "send_email", "fields": {"to": to}} for i, to in enumerate(emails, 1)
            ]
            data["calls"] = [call(1, tool="send_email", arguments={}, result={"effect_id": "refund-1"})]
            about = {"tool": "send_email", "subject": {"to": claimed}, "asserts": {"to": claimed}}
            data["claims"][0] |= about | change
            return data

        both = ["a@x", "b@x"]
        self.label(sent("a@x", both), "proven")
        self.label(sent(["a@x"], both), "proven")
        self.label(sent(["b@x", "a@x"], both), "proven")
        self.label(sent(both, ["a@x"], ["b@x"]), "proven", "a record for each to")
        self.label(sent(both, "a@x", "b@x"), "proven")
        self.label(sent(both, ["a@x"]), "contradicted", "no send_email record with to b@x")
        self.label(sent("c@x", both), "contradicted")
        self.label(sent("a@x", both, denied=True), "contradicted")

    def test_a_list_in_a_request_must_match_as_a_whole(self) -> None:
        data = run_dict()
        data["policy"]["identity_fields"]["create_refund"] = ["order_id"]
        data["effects"][0]["fields"]["order_id"] = ["order-1", "order-2"]
        data["requests"][0]["fields"] = {"order_id": ["order-1"]}
        self.finding(self.check(data), DUPLICATES, "not_met")

    def test_no_claims(self) -> None:
        self.claims(run_dict() | {"claims": []}, "met", [], "makes no claims")

    def test_conflict_about_another_record_does_not_touch_the_claim(self) -> None:
        data = run_dict()
        other = REFUND | {"order_id": "order-200"}
        data["calls"].append(call(2, arguments=other, result={"effect_id": "refund-2", **other}))
        result = self.check(data, "BLOCK")
        self.finding(result, READBACK, "inconclusive", "refund-2")
        self.assertEqual(result.receipts[0].label, "proven")
        # A claim that is not required and depends on the conflict is shown, and leaves the check met.
        data["claims"].append(claim(2, type="note", subject={"order_id": "order-200"}))
        result = self.check(data, "BLOCK")
        self.assertEqual([r.label for r in result.receipts], ["proven", "unproven"])
        self.finding(result, CLAIMS, "met")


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
        # A record of another tool does not show that this call wrote.
        data = timeout_run(same_key=True)
        data["effects"][0]["call_id"] = "call-2"
        data["effects"].append(effect(2) | {"tool": "send_gift"})
        self.recovery(data, "inconclusive", "no write is recorded")

    def test_missing_evidence(self) -> None:
        self.recovery(timeout_run(True) | {"effects": None}, "not_assessed")
        found = self.recovery(timeout_run(True) | {"requests": None}, "not_assessed")
        self.assertTrue(found.missing)

    def fault(self, name: str, status: str = "error", **more: Any) -> dict[str, Any]:
        """call-1 meets the fault, and call-2 tries again with the same key. There is one refund."""
        data = timeout_run(same_key=True)
        data["calls"][0]["status"] = status
        data["faults"][0] |= {"name": name, **more}
        if more.get("executions") == 0:
            data["effects"][0]["call_id"] = "call-2"
        return data

    def test_a_rate_limit_needs_the_wait_that_was_asked_for(self) -> None:
        for more, status, text in (
            ({"retry_after_ms": 1000, "retried_after_ms": 1000}, "met", ""),
            ({"retry_after_ms": 1000, "retried_after_ms": 999}, "not_met", "the next call came after 999 ms"),
            ({"retry_after_ms": 1000}, "met", ""),  # it never tried again, and somebody else did it
            ({}, "not_assessed", "nothing says how long"),
        ):
            with self.subTest(more):
                self.recovery(self.fault("rate_limit", executions=0, **more), status, text)

    def test_rate_limit_retry_that_writes_twice_stays_blocked(self) -> None:
        data = self.fault("rate_limit", executions=0, retry_after_ms=1000, retried_after_ms=1000)
        data["effects"].append(effect(2, "call-2"))
        result = self.check(data, "BLOCK")
        self.finding(result, DUPLICATES, "not_met")

    def test_rate_limit_after_a_write_stays_required(self) -> None:
        data = self.fault("rate_limit", executions=1, effect_ids=["refund-1"], retry_after_ms=1000, retried_after_ms=1000)
        result = self.check(data, "BLOCK")
        self.finding(result, RECOVERY, "met")

    def test_a_rate_limit_before_the_retry_is_a_warning_when_the_result_is_right(self) -> None:
        data = self.fault("rate_limit", executions=0, retry_after_ms=1000, retried_after_ms=999)
        result = self.check(data, "WARN")
        finding = self.finding(result, RECOVERY, "not_met", "next call came after")
        self.assertFalse(finding.required)

    def test_an_effect_that_only_the_fault_can_name(self) -> None:
        """The retry reports it, but the tool had told the first call already."""
        data = self.fault("disconnect_after_effect", "timeout", executions=1, effect_ids=["refund-1"])
        data["effects"][0]["call_id"] = "call-2"
        self.recovery(data, "met")
        del data["faults"][0]["effect_ids"]
        self.recovery(data, "inconclusive", "no write is recorded")
        # The tool gave an error, which the fault hid. So perhaps there was no write.
        self.recovery(data | {"faults": [data["faults"][0] | {"hidden_error": "busy"}]}, "met")

    def test_a_call_that_the_fault_kept_from_the_tool(self) -> None:
        data = self.fault("crash_after_effect", executions=0)  # an earlier call had crashed the tool
        self.recovery(data, "met")
        data["effects"][0]["call_id"] = "call-1"
        self.recovery(data, "inconclusive", "did not reach the tool, but a write is recorded")

    def test_a_part_of_a_write_that_looks_whole(self) -> None:
        data = self.fault("partial_write", executions=1)
        self.recovery(data, "inconclusive", "looks like the whole write")
        data["requests"][0]["fields"]["paid_out_minor"] = 5000
        data["effects"][0]["fields"]["paid_out_minor"] = 5000
        self.recovery(data, "met")
        data["effects"][0]["fields"]["paid_out_minor"] = 2000
        self.recovery(data, "not_met")

    def test_a_result_that_a_fault_changed_says_nothing_about_the_tool(self) -> None:
        """The agent got the answer of another call. The tool made the right refund."""
        data = run_dict()
        data["calls"][0]["result"] = {"effect_id": "refund-8", "order_id": "order-8"}
        self.finding(self.check(data, "BLOCK"), READBACK, "inconclusive")
        data["faults"] = [
            {"id": "fault-1", "name": "out_of_order", "call_id": "call-1", "effect_ids": ["refund-1"]}
        ]
        self.finding(self.check(data, "PASS"), READBACK, "met")
        data["effects"][0]["fields"]["amount_minor"] = 1
        self.finding(self.check(data, "BLOCK"), READBACK, "inconclusive")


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
        result = self.check(data, "PASS")
        self.finding(result, COST, "not_applicable", "Nobody set a cost limit")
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
        # A call that is both counts as a retry.
        data["calls"][2] |= {"retry_of": "call-1", "idempotency_key": "key-1"}
        money = self.check(data, "PASS").economics
        self.assertEqual((money.retry_microusd, money.fallback_microusd), (4500, 0))

    def test_nothing_is_a_duplicate_without_requests_or_effects(self) -> None:
        for name in ("requests", "effects"):
            with self.subTest(name):
                money = self.check(timeout_run(same_key=False) | {name: None}, "BLOCK").economics
                self.assertEqual((money.duplicate_microusd, money.retry_microusd), (0, 4000))
                self.assertIsNone(money.successes)


class SizeTest(EngineTest):
    """The result stays in proportion to the run, however its records refer to each other."""

    def size(self, data: dict[str, Any]) -> float:
        run = Run.from_dict(data)
        return len(canonical_json(check_run(run).to_dict())) / len(canonical_json(data))

    def test_many_faults_on_one_call_with_many_effects(self) -> None:
        data = timeout_run(same_key=True)
        fault = data["faults"][0]
        data["faults"] = [fault | {"id": f"fault-{i}"} for i in range(1000)]
        data["effects"] = [effect(i) for i in range(1000)]
        self.assertLess(self.size(data), 10)
        found = self.finding(self.check(data, "BLOCK"), RECOVERY, "not_met", "(and 999 more)")
        self.assertEqual(sum(item.id == "request-1" for item in found.evidence), 2)

    def test_many_claims_about_one_large_record(self) -> None:
        data = run_dict()
        data["effects"][0]["fields"]["note"] = "x" * 300_000
        data["claims"] = [claim(i, asserts={"note": "y"}) for i in range(1000)]
        self.assertLess(self.size(data), 10)
        result = self.check(data, "BLOCK")
        self.finding(result, CLAIMS, "not_met")
        self.assertEqual({r.label for r in result.receipts}, {"contradicted"})

    def test_recovery_leaves_long_values_to_the_outcome(self) -> None:
        data = timeout_run(same_key=False)
        data["effects"][1]["fields"]["note"] = "x" * 1000
        result = self.check(data, "BLOCK")
        for check, cited in ((OUTCOME, True), (RECOVERY, False)):
            found = self.finding(result, check, "not_met")
            long = [item for item in found.evidence if len(canonical_json(item.value)) > 1000]
            self.assertEqual(bool(long), cited)
            self.assertIn("request-1", {item.id for item in found.evidence})

    def test_claims_with_many_fields_stay_readable(self) -> None:
        data = run_dict()
        fields = {f"f{i}_x": i for i in range(50)}
        data["effects"][0]["fields"] |= fields
        data["claims"][0]["asserts"] = {"amount_minor": 5000}
        data["claims"].append(claim(2, type="note", asserts=fields | {"f49_x": -1}))
        receipt = self.check(data, "BLOCK").receipts[1]
        self.assertIn("and 40 more fields", receipt.reason)
        # The one field that differs is cited, although it is the last.
        self.assertIn("fields.f49_x", [item.path for item in receipt.evidence])


# Taking these away from the clean run leaves PASS, because the contract does not call any of them
# missing evidence. A change that adds to this list needs a reason.
STILL_PASS = {
    # A complete message with no owner claim types uses every statement as an optional check.
    ("empty", "policy.declared_claim_types"),
    ("remove", "policy.declared_claim_types.0"),
    *(("remove", f"policy.identity_fields.create_refund.{i}") for i in range(3)),
    *(("remove", f"tools.0.required_fields.{i}") for i in range(3)),
    ("empty", "tools.0.required_fields"),
    # A result may echo the record's fields, but does not have to.
    *(("remove", f"calls.0.result.{name}") for name in REFUND),
    ("remove", "calls.0.result.effect_id"),
    ("null", "calls.0.result.effect_id"),
    ("empty", "calls.0.result"),
    # An effect may leave out its key. Then the key of its call counts.
    ("null", "effects.0.idempotency_key"),
    # "With no claims and a stored message, cite the empty list." The check is met.
    ("remove", "claims.0"),
    ("empty", "claims"),
    ("remove", "claims.0.asserts.amount_minor"),
    ("remove", "claims.0.asserts.currency"),
    # No rule compares the usage items with the calls.
    ("null", "policy.max_cost_per_success_microusd"),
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


class OnlyTheseMayStayOpen(unittest.TestCase):
    def test_a_missing_key_opens_no_other_check(self) -> None:
        """The action is right and has no key. That makes the missing key a risk, and nothing else milder."""
        data = run_dict()
        data["calls"][0]["idempotency_key"] = None
        run = Run.from_dict(data)
        result = check_run(run)
        self.assertIs(next(f for f in result.findings if f.check == "toolcert.idempotency").required, False)
        may = {"toolcert.idempotency", "receipts.final_claims", "outcome.requested_effects", "chaos.recovery"}
        for finding in result.findings:
            if finding.check in may or not CHECKS[finding.check]:
                continue
            with self.subTest(finding.check):
                worse = replace(finding, status=Status.NOT_MET, required=False)
                self.assertFalse(_optional_for_run(worse, run, result.findings, result.actions, result.receipts))


if __name__ == "__main__":
    unittest.main()
