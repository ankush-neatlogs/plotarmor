"""One synthetic refund agent: its runs, the checks on them, and stores in memory."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import fields, replace
from typing import Any

from plotarmor import certificate as c
from plotarmor import schema as s
from plotarmor.contract import TOOL_CHECKS, Effect, RunResult, Status, Verdict
from plotarmor.engine import check_run
from plotarmor.interfaces import Conflict, Page, check_scope
from plotarmor.schema.results import NEEDED_CHECKS, check_name, named
from tests.support import run_dict

ORG, PROJECT = "org-demo", "project-demo"
START = 1_767_225_600_000  # 2026-01-01
DAY = 24 * 60 * 60 * 1000
AGENT = s.AgentVersion("refund-agent", "1.4.0", "scripted-1", "none", "a" * 64, "b" * 64)
REFUND = s.ToolDef(
    "create_refund", "1", {"type": "object", "properties": {"order_id": {}, "amount_minor": {}}},
    s.SideEffectKind.WRITE, timeout_ms=1000, identity_fields=("order_id",), content_fields=("amount_minor",),
    not_applicable={"auth": "No credentials.", "pagination": "No list.", "rate_limits": "No limit."},
)  # fmt: skip
LOOKUP = s.ToolDef("get_order", "1", {"type": "object"}, s.SideEffectKind.READ, timeout_ms=1000)
REQUEST = s.Request("ticket-1", "tickets", "create_refund", {"order_id": "order-1", "amount_minor": 5000}, 1)
FINAL = "Your refund of $50.00 for order-1 is complete."
OK = s.Payload.of({"refund_id": "refund-1"})
USAGE = s.ModelUsage("usage-1", "scripted-1", 900, 60)
READ = s.EffectsRead(
    ("create_refund",),
    (Effect("refund-1", "create_refund", "call-1", None, {"order_id": "order-1", "amount_minor": 5000}),),
)


class MemoryEvents:
    def __init__(self, *runs: Sequence[s.Event]) -> None:
        self.rows: dict[tuple[str, str, str, int], s.Event] = {}
        for run in runs:
            for event in run:
                self.append(event)

    def append(self, event: s.Event) -> None:
        key = (event.org_id, event.project_id, event.run_id, event.seq)
        if key in self.rows:
            raise s.ContractError("Event.seq", "is taken")
        self.rows[key] = event

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> list[s.Event]:
        mine = [e for (*key, seq), e in self.rows.items() if key == [org_id, project_id, run_id] and seq > after_seq]
        return sorted(mine, key=lambda event: event.seq)[:3]  # small pages, so that every reader must page


class MemoryRecords:
    """Follows the rules of `RecordStore`, also those about conflicts."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, type, str], Any] = {}

    @staticmethod
    def id_of(record: Any) -> str:
        for field in fields(record):
            if field.name.endswith("_id") and field.name not in ("org_id", "project_id"):
                return getattr(record, field.name)
        return record.digest()

    def put(self, org_id: str, project_id: str, record: Any) -> None:
        check_scope(org_id, project_id, record)
        key = (org_id, project_id, type(record), self.id_of(record))
        old = self.rows.get(key)
        if old is not None and old != record and not (isinstance(old, s.Passport) and not old.final):
            raise Conflict(key[3])
        self.rows[key] = record

    def get(self, org_id: str, project_id: str, kind: type, id: str) -> Any:
        return self.rows.get((org_id, project_id, kind, id))

    def list(
        self, org_id: str, project_id: str, kind: type, *, where: Mapping[str, str] | None = None,
        cursor: str | None = None, limit: int = 50,
    ) -> Page:  # fmt: skip
        raise NotImplementedError


def context(run_id: str = "run-1", **changes: Any) -> s.RunContext:
    base = s.RunContext(
        ORG, PROJECT, run_id, AGENT, s.Plane.BUILD, s.Mode.OBSERVE, task_id="ticket-1",
        requests=(REQUEST,), synthetic=True,
    )  # fmt: skip
    return replace(base, **changes)


def events(start: s.RunContext, *bodies: Any, tools: Sequence[s.ToolDef] = (REFUND,), at: int = START) -> list[s.Event]:
    """A run with these bodies after its start. An event is 100 ms after the one before it."""
    all_of_it = [s.RunStarted(start, tuple(tools)), *bodies]
    return [
        s.Event(start.org_id, start.project_id, start.run_id, i, at + i * 100, body)
        for i, body in enumerate(all_of_it, 1)
    ]


def call(call_id: str = "call-1", tool: str = "create_refund", **arguments: Any) -> s.ToolCall:
    return s.ToolCall(call_id, tool, "1", s.Payload.of(arguments or {"order_id": "order-1", "amount_minor": 5000}))


def answer(call_id: str = "call-1", effect_id: str | None = "refund-1") -> s.ToolResult:
    return s.ToolResult(call_id, s.ResultStatus.OK, 20, OK, effect_id=effect_id)


def final(text: str = FINAL) -> s.Message:
    return s.Message("message-1", s.Role.AGENT, s.Payload.of(text), final=True)


def ended(outcome: str = "completed", lost: int = 0) -> s.RunEnded:
    return s.RunEnded(s.RunOutcome(outcome), lost)


def good_run(run_id: str = "run-1", at: int = START, **changes: Any) -> list[s.Event]:
    return events(context(run_id, **changes), USAGE, call(), answer(), final(), READ, ended(), at=at)


def referee(run_id: str = "run-1", version: str = "1.4.0", change: Callable[[Any], None] | None = None) -> RunResult:
    """A result of the real referee, for the run in `tests.support`."""
    from plotarmor.contract import Run

    data = run_dict()
    data["run_id"], data["agent"] = run_id, {"name": "refund-agent", "version": version}
    if change is not None:
        change(data)
    return check_run(Run.from_dict(data))


def cite(run_id: str = "run-1", seq: int = 7, path: str = "body.outcome", event: s.Event | None = None) -> s.EvidenceRef:
    event = event or good_run(run_id)[seq - 1]
    return s.EvidenceRef.to(run_id, s.RecordType.EVENT, str(seq), event.to_dict(), path)


def met(name: str, subject: str | None = None, run_id: str = "run-1", **more: Any) -> s.Check:
    return s.Check(name, subject, Status.MET, "As declared.", (cite(run_id),), **more)


Results = dict[s.ClaimName, Any]


def good_checks(claim: s.ClaimName, run_id: str = "run-1") -> tuple[s.Check, ...]:
    """Every check that the promise names for this claim, all met."""
    if claim is not s.ClaimName.TOOLCERT:
        return tuple(met(check_name(claim, name), measured=1.0, limit=0.9) for name in NEEDED_CHECKS[claim])
    declared = REFUND.not_applicable
    return tuple(
        s.Check(f"toolcert.{name}", "create_refund", Status.NOT_APPLICABLE, declared[name])
        if name in declared
        else met(f"toolcert.{name}", "create_refund", run_id)
        for name in TOOL_CHECKS
    )


def claim_report(claim: s.ClaimName, *checks: s.Check, run_ids: Sequence[str] = ("run-1", "run-2")) -> s.ClaimReport:
    given = checks or good_checks(claim)
    draft = s.ClaimReport("none", ORG, PROJECT, claim, f"{claim}/1", tuple(run_ids), given, "As declared.", START + 1000)
    return named(draft, "report_id", "report")


def receipt_report(*checks: s.Check, run_ids: Sequence[str] = ("run-1", "run-2"), **more: Any) -> s.ReceiptReport:
    given = checks or (met("receipts.final_claims", "run-1"),)
    base = s.ReceiptReport("none", ORG, PROJECT, "receipts/1", tuple(run_ids), (), (), (), (), 0, given)
    return named(replace(base, **more), "report_id", "report")


def cost(total: int | None = 24_000, run_ids: Sequence[str] = ("run-1", "run-2"), successes: int = 2) -> s.OutcomeEconomics:
    parts = (None,) * 4 if total is None else (total, 0, 0, 0)
    each = None if total is None or not successes else -(-total // successes)
    unknown = tuple(run_ids) if total is None else ()
    draft = s.OutcomeEconomics(
        "none", ORG, PROJECT, tuple(run_ids), unknown, None, successes, *parts, total, each, None
    )
    return named(draft, "economics_id", "economics")


def good_results() -> Results:
    reported = (s.ClaimName.TOOLCERT, s.ClaimName.CHAOSBENCH, s.ClaimName.STABILITY)
    return {
        **{claim: claim_report(claim) for claim in reported},
        s.ClaimName.RECEIPTS: receipt_report(),
        s.ClaimName.ECONOMICS: cost(),
    }


POLICY = c.Policy(
    START - DAY,
    {"max_cost_per_success_microusd": 50_000, "max_duplicate_writes": 0},
    repeats=2,
    comparable=(
        c.Comparable("completion_rate", "stability.completion", lowest=0.9),
        c.Comparable("cost_per_success_microusd", "economics.cost_per_success", highest=20_000),
    ),
)


class Project:
    """The stores of one project with two good test runs in them."""

    def __init__(self) -> None:
        self.events = MemoryEvents(good_run("run-1"), good_run("run-2"))
        self.records = MemoryRecords()

    def evidence(self) -> c.StoredEvidence:
        return c.StoredEvidence(self.events, self.records, ORG, PROJECT)

    def store(self, *records: Any) -> None:
        for record in records:
            self.records.put(ORG, PROJECT, record)

    def assess(self, results: Results | None = None, **changes: Any) -> s.Assessment:
        used = list((results or good_results()).values())
        self.store(*(record for record in used if record.org_id == ORG))
        given: dict[str, Any] = {
            "org_id": ORG, "project_id": PROJECT, "agent": AGENT, "tools": (REFUND,),
            "policy": POLICY, "results": used, "evidence": self.evidence(), "created_at_ms": START + DAY,
        }  # fmt: skip
        return c.assess_build(**{**given, **changes})

    def certificate(self, verdict: Verdict = Verdict.PASS, **changes: Any) -> s.Certificate:
        results = good_results()
        if verdict is Verdict.WARN:
            results[s.ClaimName.ECONOMICS] = cost(200_000)
        assessment = self.assess(results, **changes)
        assert assessment.verdict is verdict, assessment.verdict
        made = c.issue(assessment, assessment.created_at_ms + 1000)
        assert made is not None
        return made

    def sign(self, certificate: s.Certificate, key: c.LocalKey) -> s.UnverifiedCertificate:
        return c.sign(certificate, key, self.evidence())


def key(seed: int = 1) -> c.LocalKey:
    """A key for tests only: its private part is a known number."""
    from plotarmor.certificate.keys import ed25519

    return c.LocalKey(ed25519().Ed25519PrivateKey.from_private_bytes(bytes([seed]) * 32))
