"""Invalid states that the contracts must refuse, each with the place and the reason that it names (QA-001).

tests/contracts/invalid.json has the first examples of every record. The cases here are the rules that
no other test of the contracts would have missed: each was found by taking the rule out. Every case
starts from a valid record and breaks one rule.
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Callable
from typing import Any

from plotarmor import schema as s
from plotarmor.contract import MAX_DEPTH, ContractError, Request, Run, RunResult, Source, Verdict, cite
from plotarmor.schema.__main__ import PUBLISHED
from tests.support import independent, result_dict, run_dict
from tests.test_contracts import put, valid

Changes = dict[str, Any]
HASH = "a" * 64
DEEP: Any = 1
for _ in range(MAX_DEPTH + 1):
    DEEP = [DEEP]


class RuleCase(unittest.TestCase):
    def refused(self, read: Callable[[Any], Any], data: Any, changes: Changes, error: str) -> None:
        """`data` is fine as it is, and with `changes` it is refused with an error that begins so."""
        read(independent(data))
        for path, value in changes.items():
            put(data, path, value)
        with self.assertRaises(ContractError) as caught:
            read(data)
        self.assertEqual(str(caught.exception)[: len(error)], error)


# record, item in its valid file, why it is wrong, what to set, how the error begins
RECORDS: list[tuple[str, int, str, Changes, str]] = [
    # A result that says more than its evidence.
    ("claim-report", 0, "met without evidence", {"checks.0.evidence": []},
     "ClaimReport.checks[0].evidence: met needs evidence"),
    ("claim-report", 0, "not assessed, and nothing says what is missing",
     {"checks.0.status": "not_assessed"}, "ClaimReport.checks[0].missing: is for not_assessed"),
    ("claim-report", 0, "met, and something is missing", {"checks.0.missing": ["a record"]},
     "ClaimReport.checks[0].missing: is for not_assessed"),
    ("claim-report", 0, "one run counts twice", {"run_ids": ["run-1", "run-1"]},
     "ClaimReport.run_ids: repeat a run"),
    ("assessment", 0, "a claim is better than its checks",
     {"claims.1.checks.0.status": "not_met"}, "Assessment.claims[1].status: must be not_met"),
    ("assessment", 0, "a claim twice, and another one not at all", {"claims.1.claim": "toolcert", "claims.1.checks": [],
     "claims.1.status": "not_assessed"}, "Assessment.claims: must be each claim of the build plane, once"),
    ("assessment", 0, "a build result with a window", {"window": {"from_ms": 1, "to_ms": 2}},
     "Assessment.window: and coverage are for production"),
    ("drift", 0, "a window that ends when it begins", {"window.to_ms": 1767225600000},
     "DriftReport.window.to_ms: must be after from_ms"),
    # Certificates.
    ("certificate", 0, "a behavior without a limit",
     {"behaviors": [{"name": "calls", "measured": 1.0, "lowest": None, "highest": None}]},
     "Certificate.behaviors[0].lowest: or highest is needed"),
    ("certificate", 0, "a measured value as text",
     {"behaviors": [{"name": "calls", "measured": "1", "lowest": 1, "highest": None}]},
     "Certificate.behaviors[0].measured: must be a finite number"),
    ("verification", 0, "valid, and nobody knows until when", {"expires_at_ms": None},
     "Verification.certificate_id: key_id and expires_at_ms are needed for valid"),
    ("verification", 0, "valid, and signed by nobody", {"key_id": None},
     "Verification.certificate_id: key_id and expires_at_ms are needed for valid"),
    # Actions and what is known about them.
    ("action-record", 0, "uncertain, with the result of a write",
     {"state": "uncertain", "confirmed_by": None}, "ActionRecord.result: and effect ids are for a done action only"),
    ("action-record", 1, "uncertain, with extra effects of a write",
     {"state": "uncertain", "confirmed_by": None, "result": None, "effect_id": None},
     "ActionRecord.result: and effect ids are for a done action only"),
    ("action-receipt", 0, "done, and nobody confirmed it", {"confirmed_by": None},
     "ActionReceipt.confirmed_by: is for a done action"),
    ("action-receipt", 0, "in doubt, and confirmed", {"state": "uncertain"},
     "ActionReceipt.confirmed_by: is for a done action"),
    ("external-action", 0, "an identity that is a list", {"identity": ["order-1"]},
     "ExternalAction.identity: must be an object"),
    ("event", 4, "a write that nothing identifies was let through", {"body.action_key": None},
     "Event.body.action_key: and slot are needed for run"),
    ("event", 8, "answered from a slot that nothing names", {"body.slot": None},
     "Event.body.action_key: and slot are needed for replay"),
    # Events.
    ("event", 6, "a timeout without an error", {"body.error": None}, "Event.body.error: is for a call that is not ok"),
    ("event", 9, "an ok call with an error", {"body.error": {"code": "x", "message": ""}},
     "Event.body.error: is for a call that is not ok"),
    ("event", 1, "a value that is too large, and here all the same",
     {"body.content": {"state": "too_large", "value": "x", "sha256": HASH}}, "Event.body.content.value: must be null"),
    ("event", 1, "a value that is too large, and nothing to know it by",
     {"body.content": {"state": "too_large", "value": None}}, "Event.body.content.sha256: is for too_large"),
    ("event", 1, "a hash of a value that is here", {"body.content.sha256": HASH},
     "Event.body.content.sha256: is for too_large"),
    ("event", 1, "complete, and something was taken out", {"body.content.removed": ["name"]},
     "Event.body.content.removed: must be empty for complete"),
    ("event", 1, "whether it is the last message, as a number", {"body.final": 1},
     "Event.body.final: must be true or false"),
    ("event", 13, "a reason that is no text", {"body.reason": 1}, "Event.body.reason: must be a string"),
    ("event", 5, "details that never end", {"body.details": {"a": DEEP}}, "Event.body.details.a"),
    ("event", 5, "details with half a character", {"body.details": {"a": "\ud800"}},
     "Event.body.details.a: contains text that is not valid Unicode"),
    ("event", 5, "details with a number as a name", {"body.details": {"a": {1: 2}}},
     "Event.body.details.a: has a key that is not text"),
    ("event", 23, "an effect of a tool that was not read", {"body.tools": []}, "Event.body.effects: has an effect of"),
    # Passport.
    ("passport", 0, "stability was left to chance", {"sections.6": {"name": "stability", "state": "not_sampled"}},
     "Passport.sections[6].state: only claims are sampled"),
    ("passport", 0, "no writes, and one counted", {"sections.2.state": "none"},
     "Passport.sections[2].count: must be 0 for none"),
    ("passport", 0, "writes on record, and nothing to show it", {"sections.2.evidence": []},
     "Passport.sections[2].evidence: recorded needs evidence"),
    ("passport", 0, "open, and already with a result", {"final": False},
     "Passport.sections: and hashes belong to the final passport"),
    ("passport", 0, "final, and any events could be meant", {"events_sha256": None},
     "Passport.events_sha256: is needed in a final passport"),
    ("passport", 0, "a list of child runs as text", {"child_run_ids": "run-2"},
     "Passport.child_run_ids: must be a list"),
    # Money.
    ("economics", 0, "an unknown run that nobody asked about",
     {"unknown_run_ids": ["run-9"], "cost_per_success_microusd": None},
     "OutcomeEconomics.unknown_run_ids: names a run that is not in run_ids"),
    ("economics", 0, "a cost per success without a success", {"successes": 0},
     "OutcomeEconomics.cost_per_success_microusd: exists only with a success"),
    ("economics", 0, "the cost per success is left out", {"cost_per_success_microusd": None},
     "OutcomeEconomics.cost_per_success_microusd: exists only with a success"),
    ("economics", 0, "a cost per success that was rounded down",
     {"useful_microusd": 21001, "total_microusd": 24601, "cost_per_success_microusd": 12300},
     "OutcomeEconomics.cost_per_success_microusd: must be total / successes, rounded up"),
    ("price-table", 0, "a price from before computers counted", {"applies_from": "1969-12-31"},
     "PriceTable.applies_from: must be 1970-01-01 or later"),
    ("receipt-report", 0, "more than every run is sampled", {"sample.rule.per_10000": 10_001},
     "ReceiptReport.sample.rule.per_10000: must be at most 10000"),
    # What a scenario or an owner asks for.
    ("scenario", 0, "a grader that is used and also left out", {"not_graded": {"limits": "slow"}},
     "Scenario.graders: each must be listed once"),
    ("scenario", 0, "claims are required, and nobody reads the answer",
     {"graders": ["state", "calls", "limits"], "not_graded": {"answer": "slow"}},
     "Scenario.graders: must include answer"),
    ("scenario", 0, "a result in a system that is not there", {"expected_records.0.pack": "email"},
     "Scenario.expected_records: names a pack without an initial state"),
    ("scenario", 0, "a fault in a tool that the agent does not have", {"fault_plan.faults.0.tool": "send_email"},
     "Scenario.tools: does not list send_email"),
    ("scenario", 0, "a tool is forbidden that the agent does not have",
     {"forbidden_calls": [{"tool": "send_email", "where": {}}]}, "Scenario.tools: does not list send_email"),
    ("judge-input", 0, "a sum of a field that no claim has", {"claim_types.0.adds_up": ["tax"]},
     "JudgeInput.claim_types[0].adds_up: names a field that is not in assert_fields"),
    ("judge-output", 0, "a claim with other words than its quote", {"claims.0.claim.text": "All done."},
     "JudgeOutput.claims[0].claim.text: must be the quoted text"),
    ("judge-output", 0, "a claim about any refund at all", {"claims.0.claim.subject": {}},
     "JudgeOutput.claims[0].claim.subject: a claim about a tool must say which record it means"),
    ("run-context", 0, "a parent, and no first run", {"parent_run_id": "run-0"},
     "RunContext.root_run_id: goes together with parent_run_id"),
    ("run-context", 0, "something that was asked for no times", {"requests.0.count": 0},
     "RunContext.requests[0].count: must be 1 or more"),
    # Tools.
    ("tool-definition", 0, "arguments that are a list", {"input_schema.type": "array"},
     "ToolDef.input_schema.type: must be 'object'"),
    ("tool-definition", 0, "properties that are a list", {"input_schema.properties": []},
     "ToolDef.input_schema.properties: must be an object"),
    ("tool-definition", 0, "content of nothing", {"identity_fields": [], "read_back": None},
     "ToolDef.content_fields: needs identity_fields"),
    ("tool-definition", 0, "a lookup of nothing", {"identity_fields": [], "content_fields": []},
     "ToolDef.read_back: needs identity_fields"),
    ("tool-definition", 0, "a check that does not exist", {"not_applicable": {"speed": "no"}},
     "ToolDef.not_applicable: unknown check 'speed'"),
]  # fmt: skip


class RecordRulesTest(RuleCase):
    def test_each_invalid_state_is_refused_for_its_own_reason(self) -> None:
        for name, item, why, changes, error in RECORDS:
            with self.subTest(name, why=why):
                self.refused(PUBLISHED[name].from_dict, valid(name)[item], changes, error)

    def test_a_repeated_id_is_refused(self) -> None:
        for name, items, error in (
            ("run-context", "requests", "RunContext.requests: repeats an id"),
            ("fault-plan", "faults", "FaultPlan.faults: repeats a fault_id"),
        ):
            with self.subTest(name):
                data = valid(name)[0]
                twice = independent([data[items][0], data[items][0]])
                if items == "faults":
                    twice[1]["on_call"] = 2  # two faults on one call are refused anyway
                self.refused(PUBLISHED[name].from_dict, data, {items: twice}, error)

    def test_a_request_for_nothing_is_refused_also_when_it_is_built_in_python(self) -> None:
        """A Request is no record, so nothing has checked it before."""
        nothing = Request("request-1", "ticket", "create_refund", {"order_id": "order-1"}, 0)
        with self.assertRaisesRegex(ContractError, r"^RunContext\.requests\[0\]\.count: must be 1 or more$"):
            s.RunContext("o", "p", "run-1", s.AgentVersion("a", "1"), s.Plane.BUILD, s.Mode.GUARD, requests=(nothing,))

    def test_a_certificate_can_only_come_from_a_build(self) -> None:
        """A production result that is right in itself, in a certificate."""
        data = valid("certificate")[0]
        data["assessment"] = production(Verdict.PASS)
        s.Assessment.from_dict(independent(data["assessment"]))
        with self.assertRaisesRegex(ContractError, "^Certificate.assessment.plane: must be build$"):
            s.Certificate.from_dict(data)

    def test_production_without_a_baseline_or_its_numbers_is_no_pass(self) -> None:
        read = s.Assessment.from_dict
        none = {"baseline_id": None, "baseline_sha256": None}
        self.refused(read, production(Verdict.PASS), none, "Assessment.baseline_id: without a baseline")
        read(production(Verdict.BLOCK) | none)
        for lacks in ("window", "coverage"):
            self.refused(read, production(Verdict.PASS), {lacks: None}, "Assessment.window: and coverage are for")
        for name, value, error in (
            ("sampled_runs", 11, "Assessment.coverage.sampled_runs: cannot be more than covered_runs"),
            ("covered_runs", 21, "Assessment.coverage.covered_runs: cannot be more than total_runs"),
        ):
            self.refused(read, production(Verdict.PASS), {f"coverage.{name}": value}, error)
        read(production(Verdict.PASS) | {"coverage": production(Verdict.PASS)["coverage"] | {"total_runs": None}})

    def test_a_signed_payload_has_one_form(self) -> None:
        """The signature covers bytes. The same certificate with other spaces would have another one."""
        data = valid("signed-certificate")[0]
        spaced = json.dumps(json.loads(data["payload"]))
        self.refused(
            s.UnverifiedCertificate.from_dict, data, {"payload": spaced},
            "UnverifiedCertificate.payload: must be canonical JSON",
        )  # fmt: skip

    def test_a_quote_must_stand_where_it_was_cited(self) -> None:
        """The record is the one that was cited, and the words are somewhere else in it."""
        event, words = valid("event")[11], "Your refund"
        ref = s.EvidenceRef.to("run-1", s.RecordType.EVENT, "12", event, "body.content.value", s.Quote(0, 11, words))
        ref.verify(event)
        moved = s.EvidenceRef.from_dict(ref.to_dict() | {"quote": {"start": 5, "end": 16, "text": words}})
        with self.assertRaisesRegex(ContractError, "does not hold the quoted text at that place"):
            moved.verify(event)

    def test_a_run_of_high_risk_must_be_one_of_the_covered(self) -> None:
        rule = s.SamplingRule("salt", 0, 1)
        self.assertEqual(rule.sample(["run-1", "run-2"], ["run-1", "run-2"]).covered_runs, 2)
        with self.assertRaisesRegex(ContractError, "^high_risk: names a run that is not covered$"):
            rule.sample(["run-1"], ["run-2"])


def production(verdict: Verdict) -> dict[str, Any]:
    """The result of a production window, in which only drift can be bad."""
    data = valid("assessment")[0]
    met = data["claims"][0]["checks"][0]
    checks = {
        "passport": "passport.final", "idempotency": "idempotency.no_duplicate_actions",
        "receipts": "receipts.final_claims", "economics": "economics.cost_per_success", "drift": "drift.version",
    }  # fmt: skip
    status = "met" if verdict is Verdict.PASS else "not_met"
    claims = [
        {"claim": claim, "status": status if claim == "drift" else "met",
         "checks": [met | {"check": check, "status": status if claim == "drift" else "met"}]}
        for claim, check in checks.items()
    ]  # fmt: skip
    return data | {
        "plane": "production", "claims": claims, "verdict": verdict.value,
        "window": {"from_ms": 1, "to_ms": 2}, "baseline_id": "certificate-1", "baseline_sha256": HASH,
        "coverage": {"total_runs": 20, "covered_runs": 10, "sampled_runs": 5, "minimum_sample": 5,
                     "sampling_rule": "salt-demo"},
    }  # fmt: skip


RUNS: list[tuple[str, Changes, str]] = [
    ("a run that is a list", {"scope": []}, "run.scope: must be an object"),
    ("a tool name with a space", {"calls.0.tool": "create refund"}, "run.calls[0].tool: must be letters"),
    ("arguments that are a list", {"calls.0.arguments": []}, "run.calls[0].arguments: must be an object"),
    ("a tool to which no check applies",
     {"tools.0.side_effect": "read", "tools.0.not_applicable": dict.fromkeys(
         ("schema", "auth", "timeout", "pagination", "rate_limits", "errors", "idempotency"), "no")},
     "run.tools[0].not_applicable: at least one check must apply"),
    ("a check that does not exist", {"tools.0.not_applicable": {"speed": "no"}},
     "run.tools[0].not_applicable: unknown check 'speed'"),
    ("a type that JSON does not have", {"tools.0.input_fields.amount_minor": "money"},
     "run.tools[0].input_fields.amount_minor: must be one of"),
    ("an identity of no field, so all refunds would be one", {"policy.identity_fields.create_refund": []},
     "run.policy.identity_fields.create_refund: must list at least one field"),
    ("an identity with a field twice", {"policy.identity_fields.create_refund": ["order_id", "order_id"]},
     "run.policy.identity_fields.create_refund: must list at least one field, each once"),
    ("a call that never ended, with an error",
     {"calls.0.status": "never_ended", "calls.0.result": None, "calls.0.error": {"code": "x", "message": ""}},
     "run.calls[0].error: a call that never ended has no error"),
    ("an error code that is a number",
     {"calls.0.status": "error", "calls.0.result": None, "calls.0.error": {"code": 500, "message": ""}},
     "run.calls[0].error.code: must be a string"),
    ("the Shield took longer than the whole call", {"calls.0.shield_ms": 121},
     "run.calls[0].shield_ms: is a part of duration_ms"),
    ("the Shield took a part of nobody knows what", {"calls.0.shield_ms": 1, "calls.0.duration_ms": None},
     "run.calls[0].shield_ms: is a part of duration_ms"),
    ("a failed call that was answered from an earlier one",
     {"calls.0.status": "timeout", "calls.0.result": None, "calls.0.answered_from":
      {"run_id": "run-0", "call_id": "call-0", "arguments": {}, "idempotency_key": None}},
     "run.calls[0].answered_from: is for an ok call"),
    ("a sum of a field that is not claimed", {"claims.0.adds_up": ["tax"]},
     "run.claims[0].adds_up: names a field that is not in asserts"),
    ("a total of nothing", {"claims.0.total": True}, "run.claims[0].total: needs adds_up"),
    ("something that did not happen, twice", {"claims.0.denied": True, "claims.0.count": 2},
     "run.claims[0].denied: cannot be together with count or total"),
    ("something that did not happen, in total",
     {"claims.0.denied": True, "claims.0.total": True, "claims.0.adds_up": ["amount_minor"]},
     "run.claims[0].denied: cannot be together with count or total"),
]  # fmt: skip

RESULTS: list[tuple[str, Changes, str]] = [
    ("another version", {"schema_version": "plotarmor.result/v9"}, "result.schema_version: must be"),
    ("a note that promises more", {"scope_note": "This agent is safe."}, "result.scope_note: must be the standard"),
    ("a run that nothing pins", {"run_sha256": "A" * 64}, "result.run_sha256: must be a sha256"),
    ("a check that does not exist", {"findings.0.check": "toolcert.speed"}, "result.findings[0].check: unknown check"),
    ("a tool check that names no tool", {"findings.0.subject": None}, "result.findings[0].subject: names the tool"),
    ("met, and something is missing", {"findings.0.missing": ["a record"]},
     "result.findings[0].missing: is only for not_assessed"),
    ("an unknown total of known parts",
     {"economics.total_microusd": None, "economics.cost_per_success_microusd": None},
     "result.economics: parts are unknown when the total is unknown"),
]  # fmt: skip


class RunRulesTest(RuleCase):
    def test_each_invalid_run_is_refused_for_its_own_reason(self) -> None:
        for why, changes, error in RUNS:
            with self.subTest(why):
                self.refused(Run.from_dict, run_dict(), changes, error)

    def test_a_missing_key_and_a_repeated_call_are_refused(self) -> None:
        data = run_dict()
        del data["calls"][0]["status"]
        with self.assertRaisesRegex(ContractError, r"^run\.calls\[0\]: missing key 'status'$"):
            Run.from_dict(data)
        data = run_dict()
        data["calls"].append(independent(data["calls"][0]))
        with self.assertRaisesRegex(ContractError, "^run.calls: repeats id 'call-1'$"):
            Run.from_dict(data)

    def test_each_invalid_result_is_refused_for_its_own_reason(self) -> None:
        for why, changes, error in RESULTS:
            with self.subTest(why):
                self.refused(RunResult.from_dict, result_dict(), changes, error)

    def test_a_policy_is_cited_without_an_id(self) -> None:
        run = Run.from_dict(run_dict())
        self.assertEqual(cite(run, Source.POLICY, None, "max_cost_per_success_microusd").value, 50000)
        with self.assertRaisesRegex(ContractError, r"^evidence\.id: must be null for policy$"):
            cite(run, Source.POLICY, "policy-1", "max_cost_per_success_microusd")


if __name__ == "__main__":
    unittest.main()
