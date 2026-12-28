"""What PlotArmor concludes: receipts, economics, passports, assessments, certificates and drift."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from plotarmor.contract import Claim, ContractError, Label, Status, Verdict, canonical_json, loads
from plotarmor.schema.action import ActionState, ConfirmedBy, ExternalAction
from plotarmor.schema.base import Positive, Record, Sha256, ToolName
from plotarmor.schema.evidence import Check, EvidenceRef, Quote, combine
from plotarmor.schema.run import AgentVersion, Plane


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


# --- Economics ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OutcomeEconomics(Record):
    """Money of a set of runs, in millionths of a US dollar. None is unknown, never zero.

    The four groups are those of the referee. If any run has an unknown cost or outcome, the cost per
    success is unknown too, and `unknown_run_ids` names those runs.
    """

    economics_id: str
    org_id: str
    project_id: str
    run_ids: tuple[str, ...]
    unknown_run_ids: tuple[str, ...]
    price_table_sha256: Sha256 | None
    successes: int
    useful_microusd: int
    retry_microusd: int
    duplicate_microusd: int
    fallback_microusd: int
    total_microusd: int
    cost_per_success_microusd: int | None
    limit_microusd: int | None
    schema_version: Literal["plotarmor.economics/v1"] = "plotarmor.economics/v1"

    def validate(self) -> None:
        parts = self.useful_microusd + self.retry_microusd + self.duplicate_microusd
        if parts + self.fallback_microusd != self.total_microusd:
            raise ContractError("total_microusd", "must be the sum of the four groups")
        if not set(self.unknown_run_ids) <= set(self.run_ids):
            raise ContractError("unknown_run_ids", "names a run that is not in run_ids")
        known = self.successes > 0 and not self.unknown_run_ids
        if (self.cost_per_success_microusd is not None) != known:
            raise ContractError("cost_per_success_microusd", "exists only with a success and no unknown run")
        # Rounded up, so that a cost never looks lower than it is.
        if known and self.cost_per_success_microusd != -(-self.total_microusd // self.successes):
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
    started_at_ms: int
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
    verdict: Verdict | None = None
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


@dataclass(frozen=True, slots=True)
class ClaimResult(Record):
    """The status follows from the checks: the first of not_met, inconclusive, not_assessed, met."""

    claim: ClaimName
    status: Status
    checks: tuple[Check, ...]

    def validate(self) -> None:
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
    schema_version: Literal["plotarmor.assessment/v1"] = "plotarmor.assessment/v1"

    def validate(self) -> None:
        if sorted(item.claim for item in self.claims) != sorted(PLANE_CLAIMS[self.plane]):
            raise ContractError("claims", f"must be each claim of the {self.plane} plane, once")
        if self.verdict is not decide(self.claims):
            raise ContractError("verdict", f"must be {decide(self.claims)} for these claims")
        production = self.plane is Plane.PRODUCTION
        if (self.window is not None) != production or (self.coverage is not None) != production:
            raise ContractError("window", "and coverage are for production, and needed there")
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
class SignedCertificate(Record):
    """`payload` is the canonical JSON of a Certificate. The signature covers exactly its bytes, so
    a reader checks the signature before it reads the payload."""

    payload: str
    key_id: str
    signature: str  # base64
    algorithm: Literal["ed25519"] = "ed25519"

    def certificate(self) -> Certificate:
        return Certificate.from_dict(loads(self.payload))

    def validate(self) -> None:
        try:
            certificate = self.certificate()
        except ContractError as exc:
            raise ContractError("payload", f"is not a certificate: {exc}") from None
        if canonical_json(certificate.to_dict()) != self.payload:
            raise ContractError("payload", "must be canonical JSON")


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

    A check that is not met is drift. A part that either side did not report is not_assessed.
    """

    report_id: str
    org_id: str
    project_id: str
    certificate_id: str
    running: AgentVersion
    window: Window
    checks: tuple[Check, ...] = field(default_factory=tuple)
    schema_version: Literal["plotarmor.drift/v1"] = "plotarmor.drift/v1"

    def validate(self) -> None:
        if not any(check.check == "drift.version" for check in self.checks):
            raise ContractError("checks", "must hold drift.version")
        if any(not check.check.startswith("drift.") for check in self.checks):
            raise ContractError("checks", "holds a check that is not about drift")

    @property
    def drifted(self) -> bool:
        return any(check.status is Status.NOT_MET for check in self.checks)
