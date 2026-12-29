"""What PlotArmor concludes: receipts, economics, passports, assessments, certificates and drift."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Literal, TypeVar, cast

from plotarmor.contract import (
    TOOL_CHECKS,
    Claim,
    ContractError,
    Label,
    Status,
    Verdict,
    added,
    canonical_json,
    loads,
)
from plotarmor.schema.action import ActionState, ConfirmedBy, ExternalAction
from plotarmor.schema.base import Positive, Record, Sha256, ToolName, sha256_of
from plotarmor.schema.evidence import Check, EvidenceRef, Quote, RecordRef, RecordType, combine, id_of
from plotarmor.schema.inputs import PriceTable, Scenario
from plotarmor.schema.run import AgentVersion, Plane
from plotarmor.schema.tool import ToolDef

R = TypeVar("R", bound=Record)


@dataclass(frozen=True, slots=True)
class Window(Record):
    """From `from_ms` up to, and not including, `to_ms`. Milliseconds since 1970."""

    from_ms: int
    to_ms: int

    def validate(self) -> None:
        if self.to_ms <= self.from_ms:
            raise ContractError("to_ms", "must be after from_ms")


# --- Receipts ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionReceipt(Record):
    """What is known about one permitted write. It holds no result of the tool.

    `stopped_call_ids` are the calls that would have repeated it. The receipt outlives the stored
    result: from `result_expires_at_ms` a repeat is refused as done instead of answered.
    """

    receipt_id: str
    run_id: str
    action: ExternalAction
    slot: Positive
    state: ActionState
    call_ids: tuple[str, ...]  # the calls that ran the tool, in order
    stopped_call_ids: tuple[str, ...]
    issued_at_ms: int
    effect_id: str | None = None
    confirmed_by: ConfirmedBy | None = None
    result_expires_at_ms: int | None = None
    evidence: tuple[EvidenceRef, ...] = ()
    schema_version: Literal["plotarmor.action-receipt/v1"] = "plotarmor.action-receipt/v1"

    def validate(self) -> None:
        if (self.state is ActionState.DONE) != (self.confirmed_by is not None):
            raise ContractError("confirmed_by", "is for a done action, and only for it")
        if self.state is ActionState.DONE and not self.evidence:
            raise ContractError("evidence", "a done action needs evidence")


@dataclass(frozen=True, slots=True)
class ClaimReceipt(Record):
    """One statement of a final message, held against the records.

    `extracted_by` names the rule or the model that found the claim. `decided_by` is always a rule:
    a model never sets the label.
    """

    receipt_id: str
    org_id: str
    project_id: str
    run_id: str
    message_id: str
    quote: Quote
    claim: Claim
    label: Label
    required: bool
    reason: str
    extracted_by: str
    decided_by: str
    evidence: tuple[EvidenceRef, ...] = ()
    schema_version: Literal["plotarmor.claim-receipt/v1"] = "plotarmor.claim-receipt/v1"

    def validate(self) -> None:
        if self.label is not Label.UNPROVEN and not self.evidence:
            raise ContractError("evidence", f"{self.label} needs evidence")
        if self.claim.text != self.quote.text:
            raise ContractError("claim.text", "must be the quoted text")


@dataclass(frozen=True, slots=True)
class SamplingRule(Record):
    """Which production runs get receipts. Set by the owner before the window opens. `salt` is any text
    that the agent cannot see, so nobody can choose a run id that is never checked.

    The runs of a window are put in the order of sha256(salt, newline, run id). The sample is the
    first `per_10000` of the range of the hash, and at least the first `minimum` runs.
    """

    salt: str
    per_10000: int
    minimum: Positive

    def validate(self) -> None:
        if self.per_10000 > 10_000:
            raise ContractError("per_10000", "must be at most 10000")

    def _place(self, run_id: str) -> str:
        return hashlib.sha256(f"{self.salt}\n{run_id}".encode()).hexdigest()

    def due(self, run_id: str) -> bool:
        """Known as soon as the run ends. `sample` may add runs when the window closes, to reach the
        minimum, and never takes one away."""
        return int(self._place(run_id), 16) * 10_000 < self.per_10000 << 256

    def sample(self, run_ids: Iterable[str], high_risk: Iterable[str] = ()) -> Sample:
        """`run_ids` are all covered runs of the window. `high_risk` are those in which a tool of a
        high risk claim type was called. They are checked too, and listed apart, because they would
        make the sample look worse or better than the window."""
        covered = sorted(set(run_ids), key=lambda run_id: (self._place(run_id), run_id))
        count = max(sum(map(self.due, covered)), min(self.minimum, len(covered)))
        chosen, risky = covered[:count], set(high_risk)
        if not risky <= set(covered):
            raise ContractError("high_risk", "names a run that is not covered")
        return Sample(
            self, len(covered), sha256_of(sorted(covered)), tuple(chosen), tuple(sorted(risky - set(chosen)))
        )


@dataclass(frozen=True, slots=True)
class Sample(Record):
    """Which runs were due. To check it, call `rule.sample` with the same runs and compare."""

    rule: SamplingRule
    covered_runs: int
    covered_sha256: Sha256  # of the sorted list of run ids
    run_ids: tuple[str, ...]
    high_risk_run_ids: tuple[str, ...] = ()

    def validate(self) -> None:
        if len(self.run_ids) < min(self.rule.minimum, self.covered_runs):
            raise ContractError("run_ids", "are fewer than the minimum")

    @property
    def due(self) -> tuple[str, ...]:
        return (*self.run_ids, *self.high_risk_run_ids)

    def coverage(self, total_runs: int | None) -> Coverage:
        """For an Assessment. `total_runs` comes from a source other than PlotArmor."""
        rule = self.rule
        text = f"runs/1: {rule.per_10000} of 10000 by sha256, at least {rule.minimum}. Rule {rule.digest()}"
        return Coverage(total_runs, self.covered_runs, len(self.run_ids), rule.minimum, text)


@dataclass(frozen=True, slots=True)
class TypeCount(Record):
    type: str
    required: bool
    proven: int
    contradicted: int
    unproven: int


@dataclass(frozen=True, slots=True)
class OpenText(Record):
    """Text that may hide a claim, and why nobody could read it."""

    run_id: str
    quote: Quote
    why: str


@dataclass(frozen=True, slots=True)
class JudgeCost(Record):
    """What the judge used for one run. PlotArmor's own cost: it is no part of the agent's economics."""

    run_id: str
    model: str | None  # None: no model was called
    failed: bool
    cost_microusd: int | None  # None is unknown, never zero


@dataclass(frozen=True, slots=True)
class ReceiptReport(Record):
    """The receipts of many runs. `checks` holds the finding of each run, and one that is
    not_assessed for what is missing."""

    report_id: str
    org_id: str
    project_id: str
    rules_version: str
    run_ids: tuple[str, ...]
    counts: tuple[TypeCount, ...]
    contradicted: tuple[str, ...]  # receipt ids
    open_texts: tuple[OpenText, ...]
    judge_costs: tuple[JudgeCost, ...]
    judge_microusd: int | None  # None if the cost of any run is unknown
    checks: tuple[Check, ...]
    records: tuple[RecordRef, ...] = ()  # the receipts that were counted
    sample: Sample | None = None
    not_sampled: int = 0
    schema_version: Literal["plotarmor.receipt-report/v1"] = "plotarmor.receipt-report/v1"

    def validate(self) -> None:
        _check_names(ClaimName.RECEIPTS, self.checks)

    @property
    def result(self) -> ClaimResult:
        """The claim Receipts, as far as this report alone can say."""
        return ClaimResult(ClaimName.RECEIPTS, combine(check.status for check in self.checks), self.checks)


# --- Economics ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OutcomeEconomics(Record):
    """Money of a set of runs, in millionths of a US dollar. None is unknown, never zero.

    The four groups are those of the referee. They and the total are sums over the runs with a known
    cost, so with an unknown run the total is a lower bound. If no run has a known cost, all five are
    None. If any run has an unknown cost or outcome, the cost per success is unknown too, and
    `unknown_run_ids` names those runs.
    """

    economics_id: str
    org_id: str
    project_id: str
    run_ids: tuple[str, ...]
    unknown_run_ids: tuple[str, ...]
    price_table_sha256: Sha256 | None
    successes: int
    useful_microusd: int | None
    retry_microusd: int | None
    duplicate_microusd: int | None
    fallback_microusd: int | None
    total_microusd: int | None
    cost_per_success_microusd: int | None
    limit_microusd: int | None
    schema_version: Literal["plotarmor.economics/v1"] = "plotarmor.economics/v1"

    def validate(self) -> None:
        parts = (self.useful_microusd, self.retry_microusd, self.duplicate_microusd, self.fallback_microusd)
        if self.total_microusd is None:
            if any(part is not None for part in parts):
                raise ContractError("total_microusd", "is unknown, so the four groups are too")
            if not self.run_ids or set(self.unknown_run_ids) != set(self.run_ids):
                raise ContractError("unknown_run_ids", "must name every run when the total is unknown")
        elif None in parts or sum(part or 0 for part in parts) != self.total_microusd:
            raise ContractError("total_microusd", "must be the sum of the four groups")
        if not set(self.unknown_run_ids) <= set(self.run_ids):
            raise ContractError("unknown_run_ids", "names a run that is not in run_ids")
        cost = None
        if self.total_microusd is not None and self.successes > 0 and not self.unknown_run_ids:
            # Rounded up, so that a cost never looks lower than it is.
            cost = -(-self.total_microusd // self.successes)
        if (self.cost_per_success_microusd is None) != (cost is None):
            raise ContractError("cost_per_success_microusd", "exists only with a success and no unknown run")
        if self.cost_per_success_microusd != cost:
            raise ContractError("cost_per_success_microusd", "must be total / successes, rounded up")


# --- Passport ----------------------------------------------------------------------------------


class SectionName(StrEnum):
    ACCEPTED = "accepted"
    TOOLS = "tools"
    ACTIONS = "actions"
    CLAIMS = "claims"
    OUTCOME = "outcome"
    COST = "cost"
    STABILITY = "stability"


class SectionState(StrEnum):
    RECORDED = "recorded"
    NONE = "none"  # the records show that there was nothing, such as no write
    NOT_SAMPLED = "not_sampled"  # claims only
    MISSING = "missing"
    CONFLICTING = "conflicting"


@dataclass(frozen=True, slots=True)
class PassportSection(Record):
    """`receipt_ids` holds action or claim receipts. `missing` says what is not there."""

    name: SectionName
    state: SectionState
    count: int = 0
    evidence: tuple[EvidenceRef, ...] = ()
    receipt_ids: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()

    def validate(self) -> None:
        if (self.state is SectionState.MISSING) != bool(self.missing):
            raise ContractError("missing", "is for a missing section, and must then say what")
        if self.state is SectionState.NOT_SAMPLED and self.name is not SectionName.CLAIMS:
            raise ContractError("state", "only claims are sampled")
        if self.state in (SectionState.NONE, SectionState.NOT_SAMPLED) and self.count:
            raise ContractError("count", f"must be 0 for {self.state}")
        if self.state not in (SectionState.MISSING, SectionState.NOT_SAMPLED) and not self.evidence:
            raise ContractError("evidence", f"{self.state} needs evidence")


@dataclass(frozen=True, slots=True)
class Passport(Record):
    """The index of one run: which evidence exists, and where. It decides nothing.

    It is open while the run goes on and is replaced once by its final form. `events_sha256` is the
    hash of the list of all events, and `result_sha256` that of the referee's RunResult. `verdict` is
    copied from that result, so that passports can be listed by it. It is about this run only.
    """

    org_id: str
    project_id: str
    run_id: str
    agent: AgentVersion
    plane: Plane
    started_at_ms: int | None  # None: an imported record does not say
    final: bool
    sections: tuple[PassportSection, ...] = ()
    ended_at_ms: int | None = None
    last_seq: int = 0
    lost_events: int = 0
    events_sha256: Sha256 | None = None
    result_sha256: Sha256 | None = None
    parent_run_id: str | None = None
    child_run_ids: tuple[str, ...] = ()
    certificate_id: str | None = None
    verdict: Verdict | None = added(None)
    schema_version: Literal["plotarmor.passport/v1"] = "plotarmor.passport/v1"

    def validate(self) -> None:
        names = [section.name for section in self.sections]
        if self.final and sorted(names) != sorted(SectionName):
            raise ContractError("sections", "a final passport has each section once")
        if not self.final and (names or self.events_sha256 or self.result_sha256):
            raise ContractError("sections", "and hashes belong to the final passport")
        if self.final and self.events_sha256 is None:
            raise ContractError("events_sha256", "is needed in a final passport")
        if self.verdict is not None and self.result_sha256 is None:
            raise ContractError("verdict", "comes from a result, so it needs result_sha256")


# --- Assessment, certificate and drift -----------------------------------------------------------


class ClaimName(StrEnum):
    """The claims of the product promise."""

    TOOLCERT = "toolcert"
    CHAOSBENCH = "chaosbench"
    STABILITY = "stability"
    RECEIPTS = "receipts"
    ECONOMICS = "economics"
    PASSPORT = "passport"
    IDEMPOTENCY = "idempotency"
    DRIFT = "drift"


_C = ClaimName
PLANE_CLAIMS: dict[Plane, tuple[ClaimName, ...]] = {
    Plane.BUILD: (_C.TOOLCERT, _C.CHAOSBENCH, _C.STABILITY, _C.RECEIPTS, _C.ECONOMICS),
    Plane.PRODUCTION: (_C.PASSPORT, _C.IDEMPOTENCY, _C.RECEIPTS, _C.ECONOMICS, _C.DRIFT),
}
NOT_REQUIRED = frozenset({ClaimName.ECONOMICS})


# The checks that each claim is made of, without the name of the claim in front. The promise names
# them, so a claim that lacks one was assessed only in part.
NEEDED_CHECKS: dict[ClaimName, tuple[str, ...]] = {
    _C.TOOLCERT: TOOL_CHECKS,  # for each tool
    _C.CHAOSBENCH: ("recovery", "retries", "task_success", "duplicate_writes"),
    _C.STABILITY: ("tools", "outputs", "side_effects", "completion"),
    _C.RECEIPTS: ("final_claims",),
    _C.ECONOMICS: ("cost_per_success",),
    _C.PASSPORT: ("final", *(name.value for name in SectionName)),
    _C.IDEMPOTENCY: ("no_duplicate_actions", "readback"),
    _C.DRIFT: ("version", "model", "prompt", "config", "tools", "behavior", "side_effects"),
}
_MORE_CHECKS: dict[ClaimName, tuple[str, ...]] = {
    _C.TOOLCERT: ("output", "read_back", "side_effect", "permissions"),
    # An unknown cost is reported by the claim economics, which PASS does not need. So the cost of the
    # repeats is compared only when it is known.
    _C.STABILITY: ("cost", "latency"),
    _C.RECEIPTS: ("sample",),
    _C.ECONOMICS: ("cost_drift",),
    _C.DRIFT: ("baseline",),
}
# What an assessment adds to any claim, always as not_assessed.
GAP_CHECKS = ("result", "record", "runs", "limit", "comparable")


def check_name(claim: ClaimName, name: str) -> str:
    """The full name of a check, such as `chaos.recovery`."""
    return f"{'chaos' if claim is ClaimName.CHAOSBENCH else claim.value}.{name}"


def _check_names(claim: ClaimName, checks: Sequence[Check]) -> None:
    known = (*NEEDED_CHECKS[claim], *_MORE_CHECKS.get(claim, ()), *GAP_CHECKS)
    names = {check_name(claim, name) for name in known}
    for i, check in enumerate(checks):
        if check.check not in names:
            raise ContractError(f"checks[{i}].check", f"{check.check!r} is no check of {claim}")


@dataclass(frozen=True, slots=True)
class ClaimReport(Record):
    """What a lane found for one claim: ToolCert, ChaosBench, Stability, the Shield or passports.
    Receipts have a `ReceiptReport`, economics has `OutcomeEconomics` and drift a `DriftReport`.

    `run_ids` are all runs that count, also those that failed. `records` are the stored records that
    the checks were made from. `headline` says in one plain sentence, with the numbers, what was
    found. `details` holds what only this lane reads.
    """

    report_id: str
    org_id: str
    project_id: str
    claim: ClaimName
    rules_version: str
    run_ids: tuple[str, ...]
    checks: tuple[Check, ...]
    headline: str
    created_at_ms: int
    records: tuple[RecordRef, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)
    schema_version: Literal["plotarmor.claim-report/v1"] = "plotarmor.claim-report/v1"

    def validate(self) -> None:
        _check_names(self.claim, self.checks)
        if len(set(self.run_ids)) != len(self.run_ids):
            raise ContractError("run_ids", "repeat a run")


@dataclass(frozen=True, slots=True)
class ClaimResult(Record):
    """The status follows from the checks: the first of not_met, inconclusive, not_assessed, met.

    To compute it again, take `records`, the results that the checks come from, with the rules of
    `rules_version`. `run_ids` are the runs behind them, and their number is the sample size. The
    command line and the web page both show `headline`, so they cannot say different things.
    """

    claim: ClaimName
    status: Status
    checks: tuple[Check, ...]
    rules_version: str | None = added(None)
    run_ids: tuple[str, ...] = added(())
    records: tuple[RecordRef, ...] = added(())
    headline: str | None = added(None)

    def validate(self) -> None:
        _check_names(self.claim, self.checks)
        expected = combine(check.status for check in self.checks)
        if self.status is not expected:
            raise ContractError("status", f"must be {expected} for these checks")


def decide(claims: Sequence[ClaimResult]) -> Verdict:
    """The only rule that turns claims into a result."""
    open_claims = [item.claim for item in claims if item.status is not Status.MET]
    if any(claim not in NOT_REQUIRED for claim in open_claims) or not claims:
        return Verdict.BLOCK
    return Verdict.WARN if open_claims else Verdict.PASS


@dataclass(frozen=True, slots=True)
class ToolPin(Record):
    name: ToolName
    version: str
    definition_sha256: Sha256


@dataclass(frozen=True, slots=True)
class Coverage(Record):
    """`total_runs` comes from a source other than PlotArmor. None means that nobody counted."""

    total_runs: int | None
    covered_runs: int
    sampled_runs: int
    minimum_sample: Positive
    sampling_rule: str

    def validate(self) -> None:
        if self.sampled_runs > self.covered_runs:
            raise ContractError("sampled_runs", "cannot be more than covered_runs")
        if self.total_runs is not None and self.covered_runs > self.total_runs:
            raise ContractError("covered_runs", "cannot be more than total_runs")


@dataclass(frozen=True, slots=True)
class Assessment(Record):
    """The result for one agent version: all claims of its plane, each once, and the verdict.

    Build: PASS gives a certificate, WARN an uncertified baseline, BLOCK this report only.
    Production: one window, measured against a baseline. `limits` are the owner's, set beforehand.

    A record only has the right shape. `certificate.unsupported` says whether its evidence is there,
    and nothing is stored as a result or signed before that.
    """

    assessment_id: str
    org_id: str
    project_id: str
    plane: Plane
    agent: AgentVersion
    tools: tuple[ToolPin, ...]
    run_ids: tuple[str, ...]
    limits: dict[str, Any]
    claims: tuple[ClaimResult, ...]
    verdict: Verdict
    rules_version: str
    created_at_ms: int
    window: Window | None = None
    coverage: Coverage | None = None
    baseline_id: str | None = None
    baseline_sha256: Sha256 | None = added(None)  # of the signed payload of that certificate
    schema_version: Literal["plotarmor.assessment/v1"] = "plotarmor.assessment/v1"

    def validate(self) -> None:
        if sorted(item.claim for item in self.claims) != sorted(PLANE_CLAIMS[self.plane]):
            raise ContractError("claims", f"must be each claim of the {self.plane} plane, once")
        if self.verdict is not decide(self.claims):
            raise ContractError("verdict", f"must be {decide(self.claims)} for these claims")
        production = self.plane is Plane.PRODUCTION
        if (self.window is not None) != production or (self.coverage is not None) != production:
            raise ContractError("window", "and coverage are for production, and needed there")
        if (self.baseline_id is None) != (self.baseline_sha256 is None):
            raise ContractError("baseline_sha256", "goes together with baseline_id")
        if self.baseline_id is None and production and self.verdict is not Verdict.BLOCK:
            raise ContractError("baseline_id", "without a baseline the result is BLOCK")


@dataclass(frozen=True, slots=True)
class Behavior(Record):
    """A measured value that the owner marked as comparable in production, with its limits."""

    name: str
    measured: float
    lowest: float | None = None
    highest: float | None = None

    def validate(self) -> None:
        if self.lowest is None and self.highest is None:
            raise ContractError("lowest", "or highest is needed: a behavior without a limit cannot drift")


@dataclass(frozen=True, slots=True)
class Certificate(Record):
    """A build result that production is measured against. Only `kind` certificate, which needs PASS,
    makes a version certified. A baseline comes from WARN and is shown as "Not certified"."""

    certificate_id: str
    kind: Literal["certificate", "baseline"]
    assessment: Assessment
    behaviors: tuple[Behavior, ...]
    issued_at_ms: int
    expires_at_ms: int
    schema_version: Literal["plotarmor.certificate/v1"] = "plotarmor.certificate/v1"

    def validate(self) -> None:
        if self.assessment.plane is not Plane.BUILD:
            raise ContractError("assessment.plane", "must be build")
        needed = {"certificate": Verdict.PASS, "baseline": Verdict.WARN}[self.kind]
        if self.assessment.verdict is not needed:
            raise ContractError("assessment.verdict", f"must be {needed} for a {self.kind}")
        if self.expires_at_ms <= self.issued_at_ms:
            raise ContractError("expires_at_ms", "must be after issued_at_ms")


@dataclass(frozen=True, slots=True)
class UnverifiedCertificate(Record):
    """A certificate as it is stored and sent. Anyone can write one, so it proves nothing by itself:
    `certificate.verify` checks it, and only its answer may be shown as a result.

    `payload` is the canonical JSON of a Certificate. The signature covers exactly its bytes, so a
    reader checks the signature before it reads the payload. `certificate_id` repeats the id in it.
    """

    certificate_id: str
    payload: str
    key_id: str
    signature: str  # base64
    algorithm: Literal["ed25519"] = "ed25519"

    def read_unverified(self) -> Certificate:
        """What the payload says. Use it to look for a certificate, never to trust one."""
        return Certificate.from_dict(loads(self.payload))

    def validate(self) -> None:
        try:
            certificate = self.read_unverified()
        except ContractError as exc:
            raise ContractError("payload", f"is not a certificate: {exc}") from None
        # Not compared with `certificate`: one that was signed before an optional field was added must
        # stay readable.
        if canonical_json(loads(self.payload)) != self.payload:
            raise ContractError("payload", "must be canonical JSON")
        if certificate.certificate_id != self.certificate_id:
            raise ContractError("certificate_id", "is not the one in the payload")


@dataclass(frozen=True, slots=True)
class Revocation(Record):
    """Takes back an assessment and its certificate for good. Nothing is deleted."""

    org_id: str
    project_id: str
    assessment_id: str
    certificate_id: str | None
    at_ms: int
    actor: str
    reason: str
    schema_version: Literal["plotarmor.revocation/v1"] = "plotarmor.revocation/v1"


class VerificationState(StrEnum):
    """The first of these that applies. Only `valid` means certified."""

    INVALID = "invalid"  # unreadable, or not what was signed
    UNKNOWN_KEY = "unknown_key"  # signed with a key that the reader does not have
    NOT_CHECKED = "not_checked"  # this machine cannot check signatures. It says nothing about this one
    KEY_WITHDRAWN = "key_withdrawn"
    REVOKED = "revoked"
    MISMATCH = "mismatch"  # for another tenant, agent version or tool set than was asked about
    NOT_YET_VALID = "not_yet_valid"
    EXPIRED = "expired"
    REVOCATION_UNKNOWN = "revocation_unknown"  # nobody could say whether it was revoked
    NOT_CERTIFIED = "not_certified"  # a sound baseline from a WARN
    VALID = "valid"


@dataclass(frozen=True, slots=True)
class Verification(Record):
    """The answer to "is this certificate good now?". It is computed for each question and not kept.

    `certificate_id`, `kind` and `expires_at_ms` are None when the signature could not be confirmed:
    nothing in the payload can be believed then. `revocations_at_ms` says how old the answer about
    revocation is. None means that there was none.
    """

    state: VerificationState
    reason: str
    checked_at_ms: int
    key_id: str | None = None
    certificate_id: str | None = None
    kind: Literal["certificate", "baseline"] | None = None
    expires_at_ms: int | None = None
    revocations_at_ms: int | None = None
    revocation: Revocation | None = None
    schema_version: Literal["plotarmor.verification/v1"] = "plotarmor.verification/v1"

    @property
    def certified(self) -> bool:
        return self.state is VerificationState.VALID

    @property
    def usable(self) -> bool:
        """Production can be measured against it. That does not make the version certified."""
        return self.state in (VerificationState.VALID, VerificationState.NOT_CERTIFIED)

    def validate(self) -> None:
        kind = {VerificationState.VALID: "certificate", VerificationState.NOT_CERTIFIED: "baseline"}
        if self.usable and self.kind != kind[self.state]:
            raise ContractError("kind", f"must be {kind[self.state]} for {self.state}")
        if self.usable and None in (self.certificate_id, self.key_id, self.expires_at_ms):
            raise ContractError("certificate_id", f"key_id and expires_at_ms are needed for {self.state}")
        if self.usable and self.revocations_at_ms is None:
            raise ContractError("revocations_at_ms", f"is needed for {self.state}")
        if self.usable and self.checked_at_ms >= (self.expires_at_ms or 0):
            raise ContractError("expires_at_ms", f"has passed, so the state is not {self.state}")
        if (self.state is VerificationState.REVOKED) != (self.revocation is not None):
            raise ContractError("revocation", "is for a revoked certificate, and only for it")


@dataclass(frozen=True, slots=True)
class DriftReport(Record):
    """The running version against its baseline: `drift.version`, `drift.model`, `drift.prompt`,
    `drift.config`, `drift.tools` and one `drift.behavior` for each comparable behavior.

    A check that is not met is drift. A part that either side did not report is not_assessed. All
    `run_ids` were compared.
    """

    report_id: str
    org_id: str
    project_id: str
    certificate_id: str
    running: AgentVersion
    window: Window
    checks: tuple[Check, ...] = field(default_factory=tuple)
    run_ids: tuple[str, ...] = added(())
    created_at_ms: int | None = added(None)
    schema_version: Literal["plotarmor.drift/v1"] = "plotarmor.drift/v1"

    def validate(self) -> None:
        if not any(check.check == "drift.version" for check in self.checks):
            raise ContractError("checks", "must hold drift.version")
        _check_names(ClaimName.DRIFT, self.checks)

    @property
    def drifted(self) -> bool:
        return any(check.status is Status.NOT_MET for check in self.checks)


RESULTS: dict[RecordType, type[Record]] = {
    RecordType.ACTION_RECEIPT: ActionReceipt,
    RecordType.CLAIM_RECEIPT: ClaimReceipt,
    RecordType.ECONOMICS: OutcomeEconomics,
    RecordType.PASSPORT: Passport,
    RecordType.CLAIM_REPORT: ClaimReport,
    RecordType.RECEIPT_REPORT: ReceiptReport,
    RecordType.DRIFT: DriftReport,
    RecordType.PRICE_TABLE: PriceTable,
    RecordType.SCENARIO: Scenario,
    RecordType.TOOL_DEFINITION: ToolDef,
}


def link(record: Record) -> RecordRef:
    """A link to a record that is stored, or will be."""
    kind = next(kind for kind, cls in RESULTS.items() if type(record) is cls)
    data = record.to_dict()
    return RecordRef(kind, id_of(kind, data), sha256_of(data))


def named(record: R, field_name: str, prefix: str) -> R:
    """The record with an id made from its content, so that the same content is never stored twice."""
    draft = replace(cast(Any, record), **{field_name: "none"})
    return cast(R, replace(draft, **{field_name: f"{prefix}-{draft.digest()[:32]}"}))
