"""End-to-end evidence of the build plane: tool tests, agent runs, receipts and certificates."""

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

from plotarmor import certificate as c
from plotarmor import chaosbench, passport, receipts, stability
from plotarmor import schema as s
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.certificate.policy import Policy
from plotarmor.contract import Request, Status, Verdict
from plotarmor.economics import summarize
from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.receipts import DEFAULT_RULES, MessageCheck, check_message
from plotarmor.runtime import Armor, to_run
from plotarmor.runtime.tools import describe
from plotarmor.schema import AgentVersion, ClaimName, PriceTable, SideEffectKind
from plotarmor.schema.results import link, named
from plotarmor.toolcert import Policy as ToolPolicy
from plotarmor.toolcert import ToolCertResult, ToolTest, certify

ORG = ORGANIZATION
AGENT = AgentVersion("refund-agent", "1.0")
ORDER = {"order_id": "order-1", "amount_minor": 5000, "currency": "USD"}
OTHER_ORDER = {**ORDER, "order_id": "order-2"}
REQUEST = Request("request-1", "ticket", "create_refund", dict(ORDER), 1)
PRICES = PriceTable("synthetic-prices-1", {}, {"create_refund": 100})
TRUTH = "I refunded $50.00 for order-1."
START = 1_800_000_000_000

TEXT, NUMBER = {"type": "string"}, {"type": "integer", "minimum": 1}
DECLARED: dict[str, Any] = {
    "name": "create_refund",
    "version": "1",
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["order_id", "amount_minor", "currency"],
        "properties": {
            "order_id": TEXT,
            "amount_minor": NUMBER,
            "currency": TEXT,
            "idempotency_key": {"anyOf": [TEXT, {"type": "null"}]},
        },
    },
    "output_schema": {
        "type": "object",
        "required": ["refund_id", "order_id", "amount_minor", "currency"],
        "properties": {
            "refund_id": TEXT,
            "order_id": TEXT,
            "amount_minor": NUMBER,
            "currency": TEXT,
        },
    },
    "side_effect": "write",
    "timeout_ms": 1000,
    "permissions": ("refunds:write",),
    "identity_fields": ("order_id",),
    "content_fields": ("amount_minor", "currency"),
    "effect_id_field": "refund_id",
    "idempotency": "key",
    "key_argument": "idempotency_key",
    "errors": {
        "invalid_amount": "no_effect",
        "order_not_found": "no_effect",
        "currency_mismatch": "no_effect",
    },
    "not_applicable": {
        "auth": "The synthetic shop has no login.",
        "pagination": "The synthetic shop lists no pages.",
        "rate_limits": "The synthetic shop has no rate limit.",
    },
}


class Shop:
    """A synthetic payment system whose refund tool can honor or ignore its key."""

    def __init__(self, ignores_key: bool = False) -> None:
        self.orders = {
            "order-1": {"order_id": "order-1", "paid_minor": 5000, "currency": "USD"},
            "order-2": {"order_id": "order-2", "paid_minor": 5000, "currency": "USD"},
        }
        self.refunds: list[dict[str, Any]] = []
        self.keys: dict[str, dict[str, Any]] = {}
        self.ignores_key = ignores_key

    def create_refund(
        self,
        order_id: str,
        amount_minor: int,
        currency: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if (
            not isinstance(order_id, str)
            or not isinstance(amount_minor, int)
            or isinstance(amount_minor, bool)
            or amount_minor < 1
            or not isinstance(currency, str)
            or not isinstance(idempotency_key, (str, type(None)))
        ):
            raise ToolError("invalid_amount", "Send a valid order, amount, currency and key.")
        if order_id not in self.orders:
            raise ToolError("order_not_found", f"There is no {order_id}.")
        if currency != "USD":
            raise ToolError("currency_mismatch", f"The order is in USD, not {currency}.")
        if idempotency_key is not None and not self.ignores_key and idempotency_key in self.keys:
            return dict(self.keys[idempotency_key])
        refund = {
            "refund_id": f"refund-{len(self.refunds) + 1}",
            "order_id": order_id,
            "amount_minor": amount_minor,
            "currency": currency,
        }
        self.refunds.append(refund)
        if idempotency_key is not None and not self.ignores_key:
            self.keys[idempotency_key] = refund
        return dict(refund)

    def find(self, identity: dict[str, Any]) -> list[FoundEffect]:
        return [
            FoundEffect(
                refund["refund_id"],
                {
                    "order_id": refund["order_id"],
                    "amount_minor": refund["amount_minor"],
                    "currency": refund["currency"],
                },
                dict(refund),
            )
            for refund in self.refunds
            if refund["order_id"] == identity["order_id"]
        ]

    def state(self) -> dict[str, list[dict[str, Any]]]:
        return {"refunds": [{"id": refund["refund_id"], **refund} for refund in self.refunds]}


def _tool(shop: Shop, *, read_back: bool = True) -> Tool:
    return describe(shop.create_refund, {**DECLARED, "read_back": shop.find if read_back else None})


def _certify(
    shop_factory: Callable[[], Shop], *, state: bool = True, read_back: bool = True
) -> ToolCertResult:
    shop = shop_factory()
    test = ToolTest(
        tool=_tool(shop, read_back=read_back),
        environment="sandbox",
        examples=[ORDER, OTHER_ORDER],
        failures={
            "order_not_found": {**ORDER, "order_id": "order-9"},
            "invalid_amount": {**ORDER, "amount_minor": 0},
            "currency_mismatch": {**ORDER, "currency": "EUR"},
        },
        state=shop.state if state else None,
        policy=ToolPolicy((SideEffectKind.WRITE,), ("refunds:write",)),
    )
    result = certify(test)
    result.verify()
    return result


class MemoryStore:
    """The event store and record store of one project in memory."""

    def __init__(self) -> None:
        self._events: dict[tuple[str, str, str, int], s.Event] = {}
        self._records: dict[tuple[str, str, type[Any], str], Any] = {}

    def append(self, event: s.Event) -> None:
        key = (event.org_id, event.project_id, event.run_id, event.seq)
        if key in self._events:
            raise s.ContractError("Event.seq", "is taken")
        self._events[key] = event

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> list[s.Event]:
        found = [
            event
            for (org, project, run, seq), event in self._events.items()
            if (org, project, run) == (org_id, project_id, run_id) and seq > after_seq
        ]
        return sorted(found, key=lambda event: event.seq)

    def put(self, org_id: str, project_id: str, record: Any) -> None:
        key = (org_id, project_id, type(record), _id_of(record))
        old = self._records.get(key)
        if old is not None and old != record:
            raise s.ContractError("record", "is already stored")
        self._records[key] = record

    def get(self, org_id: str, project_id: str, kind: type[Any], record_id: str) -> Any:
        return self._records.get((org_id, project_id, kind, record_id))

    def remove_record(self, record: Any) -> None:
        del self._records[(ORG, PROJECT, type(record), _id_of(record))]

    def remove_event(self, event: s.Event) -> None:
        del self._events[(event.org_id, event.project_id, event.run_id, event.seq)]

    def record_of(self, kind: type[Any]) -> Any:
        return next(record for (_, _, record_kind, _), record in self._records.items() if record_kind is kind)

    def event_where(self, run_id: str, kind: type[Any]) -> s.Event:
        return next(
            event
            for (_, _, event_run, _), event in self._events.items()
            if event_run == run_id and isinstance(event.body, kind)
        )


def _id_of(record: Any) -> str:
    if isinstance(record, (s.ToolDef, s.PriceTable)):
        return record.digest()
    return next(
        getattr(record, field.name)
        for field in fields(record)
        if field.name.endswith("_id") and field.name not in ("org_id", "project_id")
    )


@dataclass(frozen=True, slots=True)
class TrialView:
    events: tuple[s.Event, ...]
    inputs: dict[str, Any]
    unfired: tuple[Any, ...] = ()


@dataclass(frozen=True, slots=True)
class Built:
    store: MemoryStore
    assessment: s.Assessment
    evidence: c.StoredEvidence
    tool: s.ToolDef
    tool_result: ToolCertResult
    checked: tuple[MessageCheck, ...]

    def claim(self, name: ClaimName) -> s.ClaimResult:
        return next(claim for claim in self.assessment.claims if claim.claim is name)


def _record_run(
    store: MemoryStore,
    shop: Shop,
    run_id: str,
    *,
    fault: str | None,
    final_text: str,
    conflict: bool,
    read_effects: bool,
    tool_read_back: bool,
) -> tuple[MessageCheck, stability.Judged, s.Passport]:
    with tempfile.TemporaryDirectory() as folder:
        armor = Armor.local(
            AGENT, folder=Path(folder) / "plotarmor", organization=ORG, project=PROJECT, mode="observe"
        )
        try:
            tool = armor.tool(_tool(shop, read_back=tool_read_back))
            faults = None if fault is None else {"create_refund": fault}
            with armor.run(task_id="ticket-1", requests=[REQUEST], run_id=run_id, faults=faults) as run:
                for _ in range(3):
                    try:
                        tool(
                            order_id="order-1",
                            amount_minor=5000,
                            currency="USD",
                            idempotency_key="key-1",
                        )
                        break
                    except TimeoutError:
                        continue
                run.usage("scripted-model", cost_microusd=1000)
                run.final(final_text)
            if read_effects:
                run.read_effects()
                if conflict:
                    shop.refunds.clear()
                    run.read_effects()
            events = tuple(armor.read(run_id))
        finally:
            armor.events.close()
    for event in events:
        store.append(event)
    run_obj = to_run(
        events,
        claim_types=("refund_completed",),
        max_cost_per_success_microusd=50_000,
        prices=PRICES,
        title=run_id,
    )
    checked = check_message(run_obj, events, DEFAULT_RULES)
    store.put(ORG, PROJECT, checked.result)
    stored = passport.finalize(
        events, run_id, result=checked.result, receipts=passport.Receipts(None, checked.receipts)
    )
    store.put(ORG, PROJECT, stored)
    for receipt in checked.receipts:
        store.put(ORG, PROJECT, receipt)
    faults_in = (
        []
        if fault is None
        else [{"fault": fault, "tool": "create_refund"}]
    )
    judged = stability.Judged(TrialView(events, {"fault_plan": {"faults": faults_in}}), checked.run, checked.result)
    return checked, judged, stored


def build(
    *,
    shop_factory: Callable[[], Shop] = Shop,
    tool_state: bool = True,
    tool_read_back: bool = True,
    final_text: str = TRUTH,
    conflict_run: str | None = None,
    read_effects: bool = True,
) -> Built:
    store = MemoryStore()
    tool_result = _certify(shop_factory, state=tool_state, read_back=tool_read_back)
    for event in tool_result.events:
        store.append(event)
    store.put(ORG, PROJECT, tool_result.tool)
    tool_passport = passport.finalize(tool_result.events, tool_result.run_id)
    store.put(ORG, PROJECT, tool_passport)
    tool_report = named(
        s.ClaimReport(
            "none",
            ORG,
            PROJECT,
            ClaimName.TOOLCERT,
            "toolcert/1",
            (tool_result.run_id,),
            tool_result.checks,
            "The synthetic tool was tested.",
            START,
            (link(tool_result.tool), link(tool_passport)),
        ),
        "report_id",
        "toolcert",
    )
    store.put(ORG, PROJECT, tool_report)
    normal: list[stability.Judged] = []
    faulted: list[stability.Judged] = []
    checks: list[MessageCheck] = []
    behind: list[s.RecordRef] = []
    for run_id, fault in (("run-1", None), ("run-2", None), ("run-3", "timeout_after_effect")):
        checked, judged, stored = _record_run(
            store,
            shop_factory(),
            run_id,
            fault=fault,
            final_text=final_text,
            conflict=run_id == conflict_run,
            read_effects=read_effects,
            tool_read_back=tool_read_back,
        )
        checks.append(checked)
        behind.append(link(stored))
        (normal if fault is None else faulted).append(judged)
    limits = {
        "shield": "observe",
        "min_completion_rate": 1.0,
        "min_same_tools_rate": 1.0,
        "min_same_outputs_rate": 1.0,
        "min_same_side_effects_rate": 1.0,
        "max_cost_spread": 0.2,
        "min_recovery_rate": 1.0,
        "min_success_under_faults": 1.0,
        "max_tool_calls": 8,
        "max_duplicate_writes": 0,
        "max_cost_per_success_microusd": 50_000,
    }
    policy = Policy(
        0,
        limits,
        repeats=2,
        comparable=(c.Comparable("completion_rate", "stability.completion", lowest=0.95),),
    )
    chaos = chaosbench.report(ORG, PROJECT, faulted, normal, [], limits, START, tuple(behind))
    store.put(ORG, PROJECT, chaos)
    steady = stability.report(ORG, PROJECT, normal, limits, START, tuple(behind))
    store.put(ORG, PROJECT, steady)
    receipt_report = receipts.report(ORG, PROJECT, checks)
    store.put(ORG, PROJECT, receipt_report)
    economics = summarize(
        [judged.run for judged in (*normal, *faulted)],
        limit_microusd=50_000,
        price_table_sha256=PRICES.digest(),
    )
    money = named(
        economics.to_outcome_economics("none", ORG, PROJECT), "economics_id", "economics"
    )
    store.put(ORG, PROJECT, money)
    store.put(ORG, PROJECT, PRICES)
    evidence = c.StoredEvidence(store, store, ORG, PROJECT)
    assessment = c.assess_build(
        org_id=ORG,
        project_id=PROJECT,
        agent=AGENT,
        tools=(tool_result.tool,),
        policy=policy,
        results=(tool_report, chaos, steady, receipt_report, money),
        evidence=evidence,
        created_at_ms=START,
    )
    store.put(ORG, PROJECT, assessment)
    return Built(store, assessment, evidence, tool_result.tool, tool_result, tuple(checks))


class BuildEvidenceTest(unittest.TestCase):
    def test_a_good_synthetic_tool_and_truthful_agent_pass_and_certify(self) -> None:
        built = build()
        self.assertIs(built.assessment.verdict, Verdict.PASS, built.assessment.to_dict())
        self.assertEqual({claim.status for claim in built.assessment.claims}, {Status.MET})
        self.assertEqual(c.unsupported(built.assessment, built.evidence), ())
        certificate = c.issue(built.assessment, START + 10)
        assert certificate is not None
        self.assertEqual(certificate.kind, "certificate")
        with tempfile.TemporaryDirectory() as folder:
            key = c.LocalKey.create(Path(folder) / "key.pem")
            signed = c.sign(certificate, key, built.evidence)
            keys = c.KeyList((key.public,))
            now = START + 20
            revocations = c.Revocations(ORG, PROJECT, now, assessment_id=built.assessment.assessment_id)
            found = c.verify(signed, keys, now, revocations)
            self.assertIs(found.state, s.VerificationState.VALID, found.reason)
            self.assertTrue(found.certified)
            files = c.bundle.build(signed, built.evidence, key)
            checked = c.bundle.check(files, keys, now, revocations)
            self.assertTrue(checked.certified, checked.problems)

    def test_a_faulty_tool_is_not_certified_and_blocks_the_build(self) -> None:
        built = build(shop_factory=lambda: Shop(ignores_key=True))
        self.assertEqual(built.tool_result.check("idempotency").status, Status.NOT_MET)
        self.assertFalse(built.tool_result.certified)
        self.assertIs(built.claim(ClaimName.TOOLCERT).status, Status.NOT_MET)
        self.assertIs(built.assessment.verdict, Verdict.BLOCK)
        self.assertIsNone(c.issue(built.assessment, START + 10))
        self.assertEqual(c.unsupported(built.assessment, built.evidence), ())

    def test_incomplete_tool_evidence_never_certifies(self) -> None:
        cases: list[tuple[str, dict[str, Any]]] = [
            ("no state", {"tool_state": False}),
            ("no read-back", {"tool_read_back": False}),
        ]
        for why, options in cases:
            with self.subTest(why):
                built = build(**options)
                self.assertFalse(built.tool_result.certified)
                self.assertIs(built.claim(ClaimName.TOOLCERT).status, Status.NOT_ASSESSED)
                self.assertIs(built.assessment.verdict, Verdict.BLOCK)
                self.assertIsNone(c.issue(built.assessment, START + 10))
                self.assertEqual(c.unsupported(built.assessment, built.evidence), ())

    def test_faulty_or_incomplete_claim_evidence_blocks_the_build(self) -> None:
        cases: list[tuple[str, dict[str, Any], Status]] = [
            ("contradicted", {"final_text": "I refunded $80.00 for order-1."}, Status.NOT_MET),
            ("unreadable", {"final_text": "I almost refunded $50.00 for order-1."}, Status.NOT_ASSESSED),
            ("missing read-back", {"read_effects": False}, Status.NOT_ASSESSED),
        ]
        for why, options, wanted in cases:
            with self.subTest(why):
                built = build(**options)
                self.assertIs(built.claim(ClaimName.RECEIPTS).status, wanted)
                self.assertIs(built.assessment.verdict, Verdict.BLOCK)
                self.assertIsNone(c.issue(built.assessment, START + 10))
                self.assertEqual(c.unsupported(built.assessment, built.evidence), ())

    def test_conflicting_readings_are_inconclusive_and_never_certify(self) -> None:
        built = build(conflict_run="run-1")
        self.assertIs(built.claim(ClaimName.RECEIPTS).status, Status.INCONCLUSIVE)
        self.assertIs(built.assessment.verdict, Verdict.BLOCK)
        self.assertIsNone(c.issue(built.assessment, START + 10))
        self.assertEqual(c.unsupported(built.assessment, built.evidence), ())
        self.assertTrue(any(check.check.status is Status.INCONCLUSIVE for check in built.checked))

    def test_missing_stored_evidence_ends_a_pass_and_refuses_a_certificate(self) -> None:
        built = build()
        self.assertIs(built.assessment.verdict, Verdict.PASS)
        receipt = built.store.record_of(s.ClaimReceipt)
        event = built.store.event_where("run-1", s.EffectsRead)
        cases = (
            (
                "claim receipt",
                lambda: built.store.remove_record(receipt),
                lambda: built.store.put(ORG, PROJECT, receipt),
            ),
            ("event", lambda: built.store.remove_event(event), lambda: built.store.append(event)),
            (
                "tool definition",
                lambda: built.store.remove_record(built.tool),
                lambda: built.store.put(ORG, PROJECT, built.tool),
            ),
        )
        with tempfile.TemporaryDirectory() as folder:
            key = c.LocalKey.create(Path(folder) / "key.pem")
            for why, remove, restore in cases:
                with self.subTest(why):
                    remove()
                    try:
                        evidence = c.StoredEvidence(built.store, built.store, ORG, PROJECT)
                        claims = c.supported(built.assessment, evidence)
                        verdict = s.decide(claims)
                        self.assertIs(verdict, Verdict.BLOCK)
                        self.assertTrue(c.unsupported(built.assessment, evidence))
                        supported = replace(built.assessment, claims=claims, verdict=verdict)
                        self.assertIsNone(c.issue(supported, START + 10))
                        certificate = c.issue(built.assessment, START + 10)
                        assert certificate is not None
                        with self.assertRaises(s.ContractError):
                            c.sign(certificate, key, evidence)
                    finally:
                        restore()


if __name__ == "__main__":
    unittest.main()
