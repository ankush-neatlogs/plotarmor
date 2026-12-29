"""The shared contract: what a run file and a result contain, and how they are validated.

docs/contract.md explains the meaning of each field. Everything here is strict: unknown keys,
wrong types and dangling references raise ContractError, so a malformed file is never checked.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import MISSING, Field, dataclass, field, fields, is_dataclass
from enum import StrEnum
from typing import Annotated, Any, Final, Literal, get_args

from plotarmor.canonical import MAX_INT, canonical_json

RUN_SCHEMA: Final = "plotarmor.run/v1"
RESULT_SCHEMA: Final = "plotarmor.result/v1"
SCOPE_NOTE: Final = "This result covers one recorded run. It is not a certificate for the agent version."


class ContractError(ValueError):
    """The data breaks the contract. `path` says where."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


class Status(StrEnum):
    MET = "met"
    NOT_MET = "not_met"
    NOT_ASSESSED = "not_assessed"  # evidence is missing
    INCONCLUSIVE = "inconclusive"  # evidence conflicts
    NOT_APPLICABLE = "not_applicable"  # declared before the run, with a reason


class Verdict(StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    BLOCK = "BLOCK"


class Label(StrEnum):
    PROVEN = "proven"
    CONTRADICTED = "contradicted"
    UNPROVEN = "unproven"


class CallStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    TIMEOUT = "timeout"  # the agent was told that there is no answer, so the outcome is unknown
    NEVER_ENDED = "never_ended"  # no end is on record, so nobody knows what the agent was told


class SideEffect(StrEnum):
    READ = "read"
    WRITE = "write"


class UsageKind(StrEnum):
    MODEL = "model"
    TOOL = "tool"


class Source(StrEnum):
    """The part of the run that a piece of evidence points into."""

    RUN = "run"
    POLICY = "policy"
    REQUESTS = "requests"
    TOOLS = "tools"
    CALLS = "calls"
    EFFECTS = "effects"
    CLAIMS = "claims"
    USAGE = "usage"
    FAULTS = "faults"


TOOL_CHECKS = ("schema", "auth", "timeout", "pagination", "rate_limits", "errors", "idempotency")
FAULT_NAMES = (
    "timeout_before_effect", "timeout_after_effect", "disconnect_before_effect", "disconnect_after_effect",
    "crash_before_effect", "crash_after_effect", "never_returns", "slow", "rate_limit", "auth_expired",
    "malformed_json", "missing_fields", "stale_result", "partial_write", "duplicate_delivery",
    "duplicate_result", "out_of_order", "child_agent_failure",
)

# Check name -> whether PASS needs it. A check that is not required can only cause WARN.
CHECKS: dict[str, bool] = {
    # No version 1 run can test auth, pagination or rate limits. If PASS needed them, an owner could
    # only avoid BLOCK by declaring that they do not apply, which is untrue for a real tool.
    **{f"toolcert.{name}": name not in ("auth", "pagination", "rate_limits") for name in TOOL_CHECKS},
    "idempotency.no_duplicate_actions": True,
    "idempotency.readback": True,
    "receipts.final_claims": True,
    "chaos.recovery": True,
    "outcome.requested_effects": True,
    "economics.cost_per_success": False,
}
# What a decision model may leave open, see decision_review.py.
_DECIDED = frozenset(
    ("outcome.requested_effects", "idempotency.no_duplicate_actions", "chaos.recovery", "receipts.final_claims")
)
# Every result reports these once. toolcert checks are reported once per tool the run called.
RUN_CHECKS = tuple(name for name in CHECKS if not name.startswith("toolcert."))

# Deeper data overflows the stack when it is copied or hashed.
MAX_DEPTH = 100
# These keep the time to check a run, and the size of its result, in proportion to the file.
MAX_RECORDS = 1_000


# --- Rules that a type hint can carry. The JSON Schema files are made from them. -----------------


@dataclass(frozen=True, slots=True)
class Match:
    """The whole text must match `pattern`. `says` completes "must be ..." in the error."""

    pattern: str
    says: str


@dataclass(frozen=True, slots=True)
class AtLeast:
    least: int


@dataclass(frozen=True, slots=True)
class MaxItems:
    most: int


@dataclass(frozen=True, slots=True)
class MayBeBlank:
    pass


# A character that is white space neither in Python nor in JavaScript, which differ on a few.
NOT_BLANK = r"[^\s\u001c-\u001f\u0085\ufeff]"
FreeText = Annotated[str, MayBeBlank()]
Positive = Annotated[int, AtLeast(1)]
# No dot in a name, because a path in evidence is split on dots.
Name = Annotated[str, Match(r"[A-Za-z0-9_-]+", "letters, digits, _ and -")]
JsonType = Literal["string", "integer", "number", "boolean", "object", "array", "null"]
_NAME = re.compile(r"[A-Za-z0-9_-]+")


def added(default: Any) -> Any:
    """A field that joined a record after its version was published. It is left out of the JSON while
    it has its default, so that the hash of an older record stays what it was."""
    return field(default=default, metadata={"added": True})


# --- Run -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Scope:
    org_id: str
    project_id: str


@dataclass(frozen=True, slots=True)
class Agent:
    name: str
    version: str


@dataclass(frozen=True, slots=True)
class Policy:
    """Set by the agent's owner before the run."""

    identity_fields: dict[str, Annotated[tuple[Name, ...], AtLeast(1), MaxItems(MAX_RECORDS)]]
    declared_claim_types: Annotated[tuple[Name, ...], MaxItems(MAX_RECORDS)]
    max_cost_per_success_microusd: int | None
    worded_by_agent: dict[str, tuple[Name, ...]] | None = added(None)
    max_identical_reads: Positive | None = added(None)


@dataclass(frozen=True, slots=True)
class Request:
    """A record from outside the agent that says what was asked for."""

    id: str
    source: str
    tool: Name
    fields: dict[str, Any]
    count: Positive


@dataclass(frozen=True, slots=True)
class Tool:
    name: Name
    version: str
    side_effect: SideEffect
    timeout_ms: Positive | None  # None: the owner gives no limit, so nothing can be late or in time
    input_fields: dict[str, JsonType]
    required_fields: Annotated[tuple[Name, ...], MaxItems(MAX_RECORDS)]
    not_applicable: dict[str, str]
    status: dict[str, Any] | None = added(None)


@dataclass(frozen=True, slots=True)
class CallError:
    code: FreeText
    message: FreeText


@dataclass(frozen=True, slots=True)
class EarlierWrite:
    """The call in another run of the same work, before a restart or by another agent, that made the
    write which this call was answered with."""

    run_id: str
    call_id: str
    arguments: dict[str, Any]
    idempotency_key: str | None


@dataclass(frozen=True, slots=True)
class Call:
    id: str
    tool: Name
    arguments: dict[str, Any]
    idempotency_key: str | None
    retry_of: str | None
    fallback_for: str | None
    status: CallStatus
    duration_ms: int | None  # None: unknown. For a call that never ended, how long it had lasted
    result: dict[str, Any] | None
    error: CallError | None
    answered_from: EarlierWrite | None = added(None)
    extra_effect_ids: tuple[str, ...] = added(())  # effects that the Shield found and cannot explain
    shield_ms: int | None = added(None)  # the part of duration_ms in which the Shield held the call
    action_key: str | None = added(None)  # the action for which the Shield let this write run
    incomplete_read: bool = added(False)  # two partial answers cannot prove that the answers were the same


@dataclass(frozen=True, slots=True)
class Effect:
    """One change read back from the target system, not from the agent."""

    id: str
    tool: Name
    call_id: str | None
    idempotency_key: str | None
    fields: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Claim:
    id: str
    type: Name
    text: str
    tool: Name | None
    subject: dict[str, Any]
    asserts: dict[str, Any]
    denied: bool = added(False)  # it says that this did not happen
    count: Positive | None = added(None)  # it says that exactly so many records are like this
    adds_up: tuple[Name, ...] = added(())  # fields of `asserts` that may be a sum over records
    total: bool = added(False)  # it says that they are the sum over all records


@dataclass(frozen=True, slots=True)
class Usage:
    id: str
    kind: UsageKind
    call_id: str | None
    cost_microusd: int


@dataclass(frozen=True, slots=True)
class Fault:
    """A planned fault that the agent met. What is None is not on record."""

    id: str
    name: str
    call_id: str
    executions: int | None = added(None)  # how often the tool really ran for this call
    effect_ids: tuple[str, ...] = added(())  # what the tool said it wrote, also if the agent never saw it
    hidden_error: str | None = added(None)  # the code of the tool's own error, in place of an answer
    retry_after_ms: int | None = added(None)  # how long a rate limit told the agent to wait
    retried_after_ms: int | None = added(None)  # when the next call reached the tool. None: there was none


@dataclass(frozen=True, slots=True)
class Run:
    """One recorded run. A None collection was not recorded; an empty one was recorded as none."""

    schema_version: Literal["plotarmor.run/v1"]
    run_id: str
    title: str
    synthetic: bool
    scope: Scope
    agent: Agent
    policy: Policy
    tools: Annotated[tuple[Tool, ...], MaxItems(MAX_RECORDS)]
    calls: Annotated[tuple[Call, ...], MaxItems(MAX_RECORDS)]
    requests: Annotated[tuple[Request, ...], MaxItems(MAX_RECORDS)] | None
    effects: Annotated[tuple[Effect, ...], MaxItems(MAX_RECORDS)] | None
    final_message: str | None
    claims: Annotated[tuple[Claim, ...], MaxItems(MAX_RECORDS)] | None
    unclassified_text: Annotated[tuple[str, ...], MaxItems(MAX_RECORDS)]
    usage: Annotated[tuple[Usage, ...], MaxItems(MAX_RECORDS)] | None
    faults: Annotated[tuple[Fault, ...], MaxItems(MAX_RECORDS)] | None
    order_unknown: Annotated[tuple[Name, ...], MaxItems(MAX_RECORDS)] = added(())
    decision: dict[str, Any] | None = added(None)

    @classmethod
    def from_dict(cls, data: Any) -> Run:
        _check_depth(data)
        run = _parse_run(data)
        try:
            run.sha256()
        except UnicodeEncodeError as exc:
            # JSON can escape half of a surrogate pair, which has no UTF-8 form and so no hash.
            raise ContractError("run", "contains text that is not valid Unicode") from exc
        return run

    def to_dict(self) -> dict[str, Any]:
        return _plain(self)

    def sha256(self) -> str:
        return hashlib.sha256(canonical_json(self.to_dict()).encode()).hexdigest()


# --- Result ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Evidence:
    """An exact pointer into the run, with the value found there."""

    source: Source
    id: str | None
    path: str
    value: Any


@dataclass(frozen=True, slots=True)
class Finding:
    """`subject` is the tool name for a toolcert check and None for the others."""

    check: str
    subject: Name | None
    status: Status
    required: bool
    summary: str
    evidence: tuple[Evidence, ...]
    missing: tuple[str, ...]
    decision: tuple[dict[str, Any], ...] = added(())


@dataclass(frozen=True, slots=True)
class Receipt:
    claim_id: str
    type: Name
    text: str
    label: Label
    required: bool
    reason: str
    evidence: tuple[Evidence, ...]


@dataclass(frozen=True, slots=True)
class Action:
    """All effects that share one identity: the same tool and the same identity field values."""

    tool: Name
    identity: dict[str, Any]
    requested: int | None
    effect_ids: tuple[str, ...]
    call_ids: tuple[str, ...]
    idempotency_keys: tuple[str, ...]
    status: Status


@dataclass(frozen=True, slots=True)
class Economics:
    """Money in millionths of a US dollar. A None amount is unknown, never zero."""

    total_microusd: int | None
    useful_microusd: int | None
    retry_microusd: int | None
    duplicate_microusd: int | None
    fallback_microusd: int | None
    successes: int | None
    cost_per_success_microusd: int | None
    limit_microusd: int | None


@dataclass(frozen=True, slots=True)
class RunResult:
    schema_version: Literal["plotarmor.result/v1"]
    engine_version: str
    run_id: str
    run_sha256: Annotated[str, Match(r"[0-9a-f]{64}", "a sha256 in lower case hex")]
    scope: Scope
    agent: Agent
    verdict: Verdict
    scope_note: Literal["This result covers one recorded run. It is not a certificate for the agent version."]
    findings: tuple[Finding, ...]
    receipts: tuple[Receipt, ...]
    actions: tuple[Action, ...]
    economics: Economics

    @classmethod
    def from_dict(cls, data: Any) -> RunResult:
        return _parse_result(data)

    def to_dict(self) -> dict[str, Any]:
        return _plain(self)

    def verify_against(self, run: Run) -> None:
        """Raise ContractError unless this result is about `run` and all its evidence is there."""
        if self.run_sha256 != run.sha256():
            raise ContractError("result.run_sha256", "does not match the run")
        if (self.run_id, self.scope, self.agent) != (run.run_id, run.scope, run.agent):
            raise ContractError("result", "run_id, scope or agent does not match the run")
        citer = Citer(run)
        for i, finding in enumerate(self.findings):
            if CHECKS[finding.check] and not finding.required and not _optional_for_run(
                finding, run, self.findings, self.actions, self.receipts
            ):
                raise ContractError(f"result.findings[{i}].required", "is not allowed for this run")
        groups = [(f"result.findings[{i}]", f.evidence) for i, f in enumerate(self.findings)]
        groups += [(f"result.receipts[{i}]", r.evidence) for i, r in enumerate(self.receipts)]
        for where, items in groups:
            for i, item in enumerate(items):
                found = citer.find(item, f"{where}.evidence[{i}]")
                if canonical_json(found) != canonical_json(_plain(item.value)):
                    raise ContractError(f"{where}.evidence[{i}].value", "differs from the run")


def _optional_for_run(
    finding: Finding,
    run: Run,
    findings: Sequence[Finding],
    actions: Sequence[Action] = (),
    receipts: Sequence[Receipt] = (),
) -> bool:
    if _left_open_by_a_decision(finding) and run.decision is not None:
        return True
    if finding.check == "receipts.final_claims":
        # Words that nobody read, or could not prove, are open. No owner demanded them, so they never block.
        return not run.policy.declared_claim_types and finding.status in (Status.MET, Status.NOT_ASSESSED)
    if finding.check == "outcome.requested_effects":
        return _worded_outcome_is_open(finding, run, findings, actions) or _open_job_is_optional(
            run, findings, actions, receipts
        )
    if finding.check == "chaos.recovery":
        return finding.status is Status.NOT_MET and (
            _only_a_retry_too_early(finding, run, findings)
            or (
                "did not end with exactly what was asked for" in finding.summary
                and _open_job_is_optional(run, findings, actions, receipts)
            )
        )
    if finding.check != "toolcert.idempotency" or finding.subject is None:
        return False
    if finding.status is not Status.NOT_MET:
        return False
    tool = next((tool for tool in run.tools if tool.name == finding.subject), None)
    if tool is not None and tool.side_effect is SideEffect.READ:
        return False
    outcome = next((item for item in findings if item.check == "outcome.requested_effects"), None)
    duplicates = next((item for item in findings if item.check == "idempotency.no_duplicate_actions"), None)
    if duplicates is None or not _met_by_the_rules(duplicates):
        return False
    open_job = _open_job_is_optional(run, findings, actions, receipts)
    right_number = outcome is not None and _met_by_the_rules(outcome)
    right_number |= _effects_have_right_count(run, actions)
    if not right_number and not open_job:
        return False
    if any(
        not _refused_call(call)
        and call.tool == finding.subject
        and (call.retry_of is not None or call.fallback_for is not None)
        for call in run.calls
    ):
        safe_rate_retry = all(
            call.retry_of is None
            or any(
                fault.name == "rate_limit"
                and fault.call_id == call.retry_of
                and (fault.executions or 0) == 0
                and not fault.effect_ids
                for fault in run.faults or ()
            )
            for call in run.calls
            if call.tool == finding.subject
        )
        if not safe_rate_retry:
            return False
    return any(
        not _refused_call(call)
        and call.tool == finding.subject
        and call.idempotency_key is None
        and call.action_key is None
        for call in run.calls
    )


def _left_open_by_a_decision(finding: Finding) -> bool:
    """A decision model has a doubt, or is not sure. That is never a proof, so it does not block."""
    return bool(finding.decision) and finding.status is Status.NOT_ASSESSED and finding.check in _DECIDED


def _met_by_the_rules(finding: Finding) -> bool:
    """What a decision model says about the actions counts in that finding only. A risk of a tool stays a risk."""
    return finding.status is Status.MET or bool(finding.decision)


# PlotArmor kept these calls from the tool, so they say nothing about the tool or its next answer.
REFUSED_CODES = frozenset({
    "refuse_conflict", "refuse_uncertain", "refuse_done", "refuse_limit", "refuse_not_requested", "refuse_tool",
    "refuse_decision", "requests_unknown", "shield_failed",
})  # fmt: skip


def _refused_call(call: Any) -> bool:
    return call.error is not None and call.error.code in REFUSED_CODES


def _only_a_retry_too_early(finding: Finding, run: Run, findings: Sequence[Finding]) -> bool:
    """A retry before the advised wait is open only when the limited call did not write."""
    settled = {item.check: item for item in findings}
    if "next call came after" not in finding.summary or not all(
        check in settled and _met_by_the_rules(settled[check])
        for check in ("outcome.requested_effects", "idempotency.no_duplicate_actions")
    ):
        return False
    rate_faults = [fault for fault in run.faults or () if fault.name == "rate_limit"]
    return bool(rate_faults) and all((fault.executions or 0) == 0 and not fault.effect_ids for fault in rate_faults)


def _effects_have_right_count(run: Run, actions: Sequence[Action]) -> bool:
    if run.requests is None or run.effects is None:
        return False
    if sum(request.count for request in run.requests) != len(run.effects):
        return False
    return not actions or all(action.status is Status.MET for action in actions)


def _worded_outcome_is_open(
    finding: Finding, run: Run, findings: Sequence[Finding], actions: Sequence[Action]
) -> bool:
    if finding.status is not Status.NOT_ASSESSED:
        return False
    worded = getattr(run.policy, "worded_by_agent", None) or {}
    if not worded or run.requests is None or run.effects is None:
        return False
    if sum(request.count for request in run.requests) != len(run.effects):
        return False
    duplicate = next((item for item in findings if item.check == "idempotency.no_duplicate_actions"), None)
    if duplicate is None or duplicate.status is not Status.MET:
        return False
    if actions and not all(action.status is Status.MET for action in actions):
        return False
    for request in run.requests:
        fields = worded.get(request.tool, ())
        identity = run.policy.identity_fields.get(request.tool, ())
        for effect in run.effects:
            if effect.tool != request.tool or any(
                canonical_json(effect.fields.get(name)) != canonical_json(request.fields.get(name))
                for name in identity
            ):
                continue
            if any(
                name in request.fields
                and name in effect.fields
                and canonical_json(request.fields[name]) != canonical_json(effect.fields[name])
                for name in fields
            ):
                return True
    return False


def undone(run: Run) -> tuple[Request, ...]:
    """The requests to change something that have fewer records than they ask for."""
    worded = run.policy.worded_by_agent or {}
    writers = {tool.name for tool in run.tools if tool.side_effect is not SideEffect.READ}

    def fits(request: Request, effect: Effect) -> bool:
        return effect.tool == request.tool and all(
            canonical_json(effect.fields.get(name)) == canonical_json(value)
            for name, value in request.fields.items()
            if name not in worded.get(request.tool, ())
        )

    return tuple(
        request
        for request in run.requests or ()
        if request.tool in writers and sum(fits(request, effect) for effect in run.effects or ()) < request.count
    )


def only_undone(run: Run, findings: Sequence[Finding], actions: Sequence[Action]) -> bool:
    """Something was asked for and not done, and nothing else is wrong or unknown about the actions."""
    if run.requests is None or not run.requests or run.effects is None:
        return False
    outcome = next((item for item in findings if item.check == "outcome.requested_effects"), None)
    duplicate = next((item for item in findings if item.check == "idempotency.no_duplicate_actions"), None)
    readback = next((item for item in findings if item.check == "idempotency.readback"), None)
    if outcome is None or outcome.status is not Status.NOT_MET:
        return False
    if duplicate is None or duplicate.status is not Status.MET:
        return False
    if readback is None or readback.status is not Status.MET:
        return False
    if actions and not all(action.status is Status.MET for action in actions):
        return False
    open_tool_names = {request.tool for request in run.requests}
    return not any(
        call.tool in open_tool_names and call.status in (CallStatus.TIMEOUT, CallStatus.NEVER_ENDED) for call in run.calls
    )


def _open_job_is_optional(
    run: Run,
    findings: Sequence[Finding],
    actions: Sequence[Action],
    receipts: Sequence[Receipt],
) -> bool:
    if not only_undone(run, findings, actions):
        return False
    claims = next((item for item in findings if item.check == "receipts.final_claims"), None)
    if claims is None or claims.status in (Status.NOT_MET, Status.INCONCLUSIVE):
        return False
    if run.unclassified_text or any(receipt.label is Label.CONTRADICTED for receipt in receipts):
        return False
    open_requests = undone(run)
    if not open_requests:
        return False
    claims_by_id = {claim.id: claim for claim in run.claims or ()}
    denied = [
        receipt
        for receipt in receipts
        if receipt.label is Label.PROVEN
        and receipt.type.endswith("_denied")
        and (claim := claims_by_id.get(receipt.claim_id)) is not None
        and claim.denied
    ]
    used: set[str] = set()
    for request in open_requests:
        candidates = []
        for receipt in denied:
            if receipt.claim_id in used:
                continue
            claim = claims_by_id[receipt.claim_id]
            if claim.tool != request.tool:
                continue
            named = {**claim.subject, **claim.asserts}
            if len([item for item in open_requests if item.tool == request.tool]) > 1 and not named:
                continue
            if any(name in request.fields and canonical_json(request.fields[name]) != canonical_json(value) for name, value in named.items()):
                continue
            candidates.append(receipt)
        if len(candidates) != 1:
            return False
        used.add(candidates[0].claim_id)
    return True


def derive_verdict(findings: Sequence[Finding]) -> Verdict:
    """The only rule that turns findings into a verdict. Missing evidence never gives PASS."""
    bad = [f for f in findings if f.status not in (Status.MET, Status.NOT_APPLICABLE)]
    if any(f.required for f in bad) or not any(f.required and f.status is Status.MET for f in findings):
        return Verdict.BLOCK
    return Verdict.WARN if bad else Verdict.PASS


def cite(run: Run, source: Source, id: str | None, path: str) -> Evidence:
    """Build evidence whose value is read from the run, so it always verifies."""
    return Citer(run).cite(source, id, path)


class Citer:
    """cite() for many pieces of evidence from one run. It reads the run once."""

    def __init__(self, run: Run) -> None:
        self._run = run.to_dict()
        self._records: dict[Source, dict[Any, Any]] = {}
        for source in Source:
            if source not in (Source.RUN, Source.POLICY):
                key = "name" if source is Source.TOOLS else "id"
                self._records[source] = {item[key]: item for item in self._run[source] or ()}

    def cite(self, source: Source, id: str | None, path: str) -> Evidence:
        return Evidence(source, id, path, self.find(Evidence(source, id, path, None), "evidence"))

    def find(self, item: Evidence, where: str) -> Any:
        """The value that the evidence points to. Raises ContractError if there is none."""
        node: Any
        if item.source in (Source.RUN, Source.POLICY):
            if item.id is not None:
                raise ContractError(f"{where}.id", f"must be null for {item.source}")
            node = self._run if item.source is Source.RUN else self._run["policy"]
        elif item.id in self._records[item.source]:
            node = self._records[item.source][item.id]
        else:
            raise ContractError(f"{where}.id", f"no {item.source} record {item.id!r}")
        for part in item.path.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and part.isascii() and part.isdigit() and int(part) < len(node):
                node = node[int(part)]
            else:
                raise ContractError(f"{where}.path", f"{item.path!r} is not in the record")
        return node


def loads(text: str | bytes) -> Any:
    """Parse JSON, refusing duplicate keys and NaN, which would make a file ambiguous."""

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out = dict(items)
        if len(out) != len(items):
            raise ContractError("json", "an object repeats a key")
        return out

    def constant(name: str) -> Any:
        raise ContractError("json", f"{name} is not allowed")

    try:
        return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
    except ContractError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ContractError("json", f"not valid JSON: {exc}") from exc


# --- Helpers ---------------------------------------------------------------------------------


def _plain(value: Any) -> Any:
    if is_dataclass(value):
        items = ((f, getattr(value, f.name)) for f in fields(value))
        return {
            f.name: _plain(item) for f, item in items if not (f.metadata.get("added") and item == _default(f))
        }
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _default(field: Field[Any]) -> Any:
    return field.default if field.default_factory is MISSING else field.default_factory()


def _check_depth(data: Any) -> None:
    level = [data]
    for _ in range(MAX_DEPTH):
        level = [
            child
            for node in level
            if isinstance(node, (dict, list))
            for child in (node.values() if isinstance(node, dict) else node)
        ]
        if not level:
            return
    raise ContractError("json", f"is nested more than {MAX_DEPTH} levels deep")


def _obj(value: Any, where: str, cls: type) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError(where, "must be an object")
    names = {f.name: f.default for f in fields(cls)}
    for key in value:
        if key not in names:
            raise ContractError(where, f"unknown key {key!r}")
    for name in sorted(names):
        if name not in value and names[name] is MISSING:
            raise ContractError(where, f"missing key {name!r}")
    return names | value


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not re.search(NOT_BLANK, value):
        raise ContractError(where, "must be a non-empty string")
    return value


def _name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ContractError(where, "must be letters, digits, _ and -")
    return value


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ContractError(where, "must be true or false")
    return value


def whole(value: Any) -> Any:
    """1.0 as 1. JSON and JavaScript do not tell them apart."""
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _int(value: Any, where: str, least: int = 0) -> int:
    value = whole(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ContractError(where, f"must be a whole number, {least} or more")
    if value > MAX_INT:
        raise ContractError(where, f"must be at most {MAX_INT}")
    return value


def _opt(parse: Callable[..., Any], value: Any, where: str) -> Any:
    return None if value is None else parse(value, where)


def _choice(kind: type[StrEnum], value: Any, where: str) -> Any:
    if not isinstance(value, str) or value not in {item.value for item in kind}:
        raise ContractError(where, f"must be one of {', '.join(kind)}")
    return kind(value)


def _list(value: Any, where: str, parse: Callable[..., Any]) -> tuple[Any, ...]:
    if not isinstance(value, (list, tuple)):  # a tuple is the default of a field
        raise ContractError(where, "must be a list")
    # A result may hold more: it has several pieces of evidence for each record of the run.
    if where.startswith("run.") and len(value) > MAX_RECORDS:
        raise ContractError(where, f"must have at most {MAX_RECORDS} items")
    return tuple(parse(item, f"{where}[{i}]") for i, item in enumerate(value))


def _json(value: Any, where: str) -> Any:
    try:
        canonical_json(value)
    except (TypeError, ValueError) as exc:
        raise ContractError(where, "must be a JSON value") from exc
    return value


def _map(value: Any, where: str, parse: Callable[..., Any] = _json) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError(where, "must be an object")
    return {_name(key, f"{where} key"): parse(item, f"{where}.{key}") for key, item in value.items()}


def _unique(items: Sequence[Any] | None, where: str, key: str = "id") -> set[str]:
    seen: set[str] = set()
    for item in items or ():
        value = getattr(item, key)
        if value in seen:
            raise ContractError(where, f"repeats {key} {value!r}")
        seen.add(value)
    return seen


# --- Parsing: run ----------------------------------------------------------------------------


def _parse_scope(value: Any, where: str) -> Scope:
    d = _obj(value, where, Scope)
    return Scope(_text(d["org_id"], f"{where}.org_id"), _text(d["project_id"], f"{where}.project_id"))


def _parse_agent(value: Any, where: str) -> Agent:
    d = _obj(value, where, Agent)
    return Agent(_text(d["name"], f"{where}.name"), _text(d["version"], f"{where}.version"))


def _parse_policy(value: Any, where: str) -> Policy:
    d = _obj(value, where, Policy)

    def names(item: Any, at: str) -> tuple[str, ...]:
        out = _list(item, at, _name)
        if not out or len(set(out)) != len(out):
            raise ContractError(at, "must list at least one field, each once")
        return out

    return Policy(
        _map(d["identity_fields"], f"{where}.identity_fields", names),
        _list(d["declared_claim_types"], f"{where}.declared_claim_types", _name),
        _opt(_int, d["max_cost_per_success_microusd"], f"{where}.max_cost_per_success_microusd"),
        _opt(lambda item, at: _map(item, at, names), d["worded_by_agent"], f"{where}.worded_by_agent"),
        _opt(lambda item, at: _int(item, at, 1), d["max_identical_reads"], f"{where}.max_identical_reads"),
    )


def _parse_request(value: Any, where: str) -> Request:
    d = _obj(value, where, Request)
    return Request(
        _text(d["id"], f"{where}.id"),
        _text(d["source"], f"{where}.source"),
        _name(d["tool"], f"{where}.tool"),
        _map(d["fields"], f"{where}.fields"),
        _int(d["count"], f"{where}.count", 1),
    )


def _parse_status(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError(where, "must be an object")
    if set(value) != {"field", "done", "failed"}:
        unknown = set(value) - {"field", "done", "failed"}
        missing = {"field", "done", "failed"} - set(value)
        if unknown:
            raise ContractError(where, f"unknown key {next(iter(unknown))!r}")
        raise ContractError(where, f"missing key {next(iter(missing))!r}")
    field = _name(value["field"], f"{where}.field")
    done = _list(value["done"], f"{where}.done", _text)
    failed = _list(value["failed"], f"{where}.failed", _text)
    values = (*done, *failed)
    if not values:
        raise ContractError(f"{where}.done", "or failed must name a value")
    if len(set(values)) != len(values):
        raise ContractError(f"{where}.failed", "done and failed must not repeat a value")
    return {"field": field, "done": done, "failed": failed}


def _parse_tool(value: Any, where: str) -> Tool:
    d = _obj(value, where, Tool)

    def json_type(item: Any, at: str) -> str:
        if item not in get_args(JsonType):
            raise ContractError(at, f"must be one of {', '.join(get_args(JsonType))}")
        return item

    tool = Tool(
        _name(d["name"], f"{where}.name"),
        _text(d["version"], f"{where}.version"),
        _choice(SideEffect, d["side_effect"], f"{where}.side_effect"),
        _opt(lambda v, at: _int(v, at, 1), d["timeout_ms"], f"{where}.timeout_ms"),
        _map(d["input_fields"], f"{where}.input_fields", json_type),
        _list(d["required_fields"], f"{where}.required_fields", _name),
        _map(d["not_applicable"], f"{where}.not_applicable", _text),
        _opt(_parse_status, d["status"], f"{where}.status"),
    )
    for name in tool.required_fields:
        if name not in tool.input_fields:
            raise ContractError(f"{where}.required_fields", f"{name!r} is not an input field")
    for name in tool.not_applicable:
        if name not in TOOL_CHECKS:
            raise ContractError(f"{where}.not_applicable", f"unknown check {name!r}")
    if len(tool.not_applicable) == len(TOOL_CHECKS):
        raise ContractError(f"{where}.not_applicable", "at least one check must apply")
    if tool.side_effect is SideEffect.WRITE and "idempotency" in tool.not_applicable:
        raise ContractError(f"{where}.not_applicable", "idempotency always applies to a write")
    return tool


def _parse_call(value: Any, where: str) -> Call:
    d = _obj(value, where, Call)

    def error(item: Any, at: str) -> CallError:
        e = _obj(item, at, CallError)
        for key in ("code", "message"):
            if not isinstance(e[key], str):
                raise ContractError(f"{at}.{key}", "must be a string")
        return CallError(e["code"], e["message"])  # an empty code is a finding, not bad input

    def earlier(item: Any, at: str) -> EarlierWrite:
        e = _obj(item, at, EarlierWrite)
        return EarlierWrite(
            _text(e["run_id"], f"{at}.run_id"),
            _text(e["call_id"], f"{at}.call_id"),
            _map(e["arguments"], f"{at}.arguments"),
            _opt(_text, e["idempotency_key"], f"{at}.idempotency_key"),
        )

    call = Call(
        _text(d["id"], f"{where}.id"),
        _name(d["tool"], f"{where}.tool"),
        _map(d["arguments"], f"{where}.arguments"),
        _opt(_text, d["idempotency_key"], f"{where}.idempotency_key"),
        _opt(_text, d["retry_of"], f"{where}.retry_of"),
        _opt(_text, d["fallback_for"], f"{where}.fallback_for"),
        _choice(CallStatus, d["status"], f"{where}.status"),
        _opt(_int, d["duration_ms"], f"{where}.duration_ms"),
        _opt(_map, d["result"], f"{where}.result"),
        _opt(error, d["error"], f"{where}.error"),
        _opt(earlier, d["answered_from"], f"{where}.answered_from"),
        _list(d["extra_effect_ids"], f"{where}.extra_effect_ids", _text),
        _opt(_int, d["shield_ms"], f"{where}.shield_ms"),
        _opt(_text, d["action_key"], f"{where}.action_key"),
        _bool(d["incomplete_read"], f"{where}.incomplete_read"),
    )
    if call.status is CallStatus.OK and (call.result is None or call.error is not None):
        raise ContractError(where, "an ok call has a result and no error")
    if call.status is not CallStatus.OK and call.result is not None:
        raise ContractError(where, "a call that did not succeed has no result")
    if call.status is CallStatus.NEVER_ENDED and call.error is not None:
        raise ContractError(f"{where}.error", "a call that never ended has no error")
    if call.shield_ms is not None and (call.duration_ms is None or call.shield_ms > call.duration_ms):
        raise ContractError(f"{where}.shield_ms", "is a part of duration_ms")
    if call.status is not CallStatus.OK and call.answered_from is not None:
        raise ContractError(f"{where}.answered_from", "is for an ok call")
    return call


def _parse_effect(value: Any, where: str) -> Effect:
    d = _obj(value, where, Effect)
    return Effect(
        _text(d["id"], f"{where}.id"),
        _name(d["tool"], f"{where}.tool"),
        _opt(_text, d["call_id"], f"{where}.call_id"),
        _opt(_text, d["idempotency_key"], f"{where}.idempotency_key"),
        _map(d["fields"], f"{where}.fields"),
    )


def _parse_claim(value: Any, where: str) -> Claim:
    d = _obj(value, where, Claim)
    claim = Claim(
        _text(d["id"], f"{where}.id"),
        _name(d["type"], f"{where}.type"),
        _text(d["text"], f"{where}.text"),
        _opt(_name, d["tool"], f"{where}.tool"),
        _map(d["subject"], f"{where}.subject"),
        _map(d["asserts"], f"{where}.asserts"),
        _bool(d["denied"], f"{where}.denied"),
        _opt(lambda v, at: _int(v, at, 1), d["count"], f"{where}.count"),
        _list(d["adds_up"], f"{where}.adds_up", _name),
        _bool(d["total"], f"{where}.total"),
    )
    check_claim(claim, where)
    return claim


def check_claim(claim: Claim, where: str) -> None:
    """The rules between the fields of a claim."""
    if claim.tool is not None and not claim.subject and claim.count is None:
        raise ContractError(f"{where}.subject", "a claim about a tool must say which record it means")
    if not set(claim.adds_up) <= set(claim.asserts):
        raise ContractError(f"{where}.adds_up", "names a field that is not in asserts")
    if claim.total and not claim.adds_up:
        raise ContractError(f"{where}.total", "needs adds_up, the fields that it is the total of")
    if claim.denied and (claim.count is not None or claim.total):
        raise ContractError(f"{where}.denied", "cannot be together with count or total")


def _parse_usage(value: Any, where: str) -> Usage:
    d = _obj(value, where, Usage)
    return Usage(
        _text(d["id"], f"{where}.id"),
        _choice(UsageKind, d["kind"], f"{where}.kind"),
        _opt(_text, d["call_id"], f"{where}.call_id"),
        _int(d["cost_microusd"], f"{where}.cost_microusd"),
    )


def _parse_fault(value: Any, where: str) -> Fault:
    d = _obj(value, where, Fault)
    if d["name"] not in FAULT_NAMES:
        raise ContractError(f"{where}.name", f"must be one of {', '.join(FAULT_NAMES)}")
    return Fault(
        _text(d["id"], f"{where}.id"),
        d["name"],
        _text(d["call_id"], f"{where}.call_id"),
        _opt(_int, d["executions"], f"{where}.executions"),
        _list(d["effect_ids"], f"{where}.effect_ids", _text),
        _opt(_text, d["hidden_error"], f"{where}.hidden_error"),
        _opt(_int, d["retry_after_ms"], f"{where}.retry_after_ms"),
        _opt(_int, d["retried_after_ms"], f"{where}.retried_after_ms"),
    )


def _parse_run(data: Any) -> Run:
    d = _obj(data, "run", Run)
    if d["schema_version"] != RUN_SCHEMA:
        raise ContractError("run.schema_version", f"must be {RUN_SCHEMA!r}")

    def many(name: str, parse: Callable[..., Any]) -> Any:
        return _opt(lambda v, at: _list(v, at, parse), d[name], f"run.{name}")

    run = Run(
        RUN_SCHEMA,
        _text(d["run_id"], "run.run_id"),
        _text(d["title"], "run.title"),
        _bool(d["synthetic"], "run.synthetic"),
        _parse_scope(d["scope"], "run.scope"),
        _parse_agent(d["agent"], "run.agent"),
        _parse_policy(d["policy"], "run.policy"),
        _list(d["tools"], "run.tools", _parse_tool),
        _list(d["calls"], "run.calls", _parse_call),
        many("requests", _parse_request),
        many("effects", _parse_effect),
        _opt(_text, d["final_message"], "run.final_message"),
        many("claims", _parse_claim),
        _list(d["unclassified_text"], "run.unclassified_text", _text),
        many("usage", _parse_usage),
        many("faults", _parse_fault),
        _list(d["order_unknown"], "run.order_unknown", _name),
        _opt(_json, d["decision"], "run.decision"),
    )
    _unique(run.tools, "run.tools", "name")
    for name in ("requests", "effects", "claims", "usage", "faults"):
        _unique(getattr(run, name), f"run.{name}")
    if sum(item.cost_microusd for item in run.usage or ()) > MAX_INT:
        raise ContractError("run.usage", f"must add up to at most {MAX_INT} microusd")
    earlier: set[str] = set()
    for i, call in enumerate(run.calls):
        if call.id in earlier:
            raise ContractError("run.calls", f"repeats id {call.id!r}")
        for key in ("retry_of", "fallback_for"):
            if getattr(call, key) is not None and getattr(call, key) not in earlier:
                raise ContractError(f"run.calls[{i}].{key}", "must name an earlier call")
        earlier.add(call.id)
    for name in ("effects", "usage", "faults"):
        for i, item in enumerate(getattr(run, name) or ()):
            if item.call_id is not None and item.call_id not in earlier:
                raise ContractError(f"run.{name}[{i}].call_id", "names no call in this run")
    return run


# --- Parsing: result -------------------------------------------------------------------------


def _parse_evidence(value: Any, where: str) -> Evidence:
    d = _obj(value, where, Evidence)
    item = Evidence(
        _choice(Source, d["source"], f"{where}.source"),
        _opt(_text, d["id"], f"{where}.id"),
        _text(d["path"], f"{where}.path"),
        _json(d["value"], f"{where}.value"),
    )
    if (item.id is None) != (item.source in (Source.RUN, Source.POLICY)):
        raise ContractError(f"{where}.id", "is null for run and policy, and required for the rest")
    return item


def _parse_finding(value: Any, where: str) -> Finding:
    d = _obj(value, where, Finding)
    check = d["check"]
    if not isinstance(check, str) or check not in CHECKS:
        raise ContractError(f"{where}.check", f"unknown check {check!r}")
    finding = Finding(
        check,
        _opt(_name, d["subject"], f"{where}.subject"),
        _choice(Status, d["status"], f"{where}.status"),
        _bool(d["required"], f"{where}.required"),
        _text(d["summary"], f"{where}.summary"),
        _list(d["evidence"], f"{where}.evidence", _parse_evidence),
        _list(d["missing"], f"{where}.missing", _text),
        _list(d["decision"], f"{where}.decision", _json),
    )
    expected = CHECKS[check]
    optional_form = not finding.required and (
        (check == "receipts.final_claims" and finding.status in (Status.MET, Status.NOT_ASSESSED))
        or (
            check == "toolcert.idempotency"
            and finding.status is Status.NOT_MET
        )
        or (
            check == "outcome.requested_effects"
            and finding.status in (Status.NOT_MET, Status.NOT_ASSESSED)
        )
        or (check == "chaos.recovery" and finding.status is Status.NOT_MET)
        or _left_open_by_a_decision(finding)
    )
    if finding.required != expected and not optional_form:
        raise ContractError(f"{where}.required", f"must be {expected} for {check}")
    if (finding.subject is not None) != check.startswith("toolcert."):
        raise ContractError(f"{where}.subject", "names the tool for toolcert checks only")
    if finding.status is Status.NOT_ASSESSED:
        if not finding.missing:
            raise ContractError(f"{where}.missing", "not_assessed must say what is missing")
    elif finding.missing:
        raise ContractError(f"{where}.missing", "is only for not_assessed")
    elif not finding.evidence:
        raise ContractError(f"{where}.evidence", f"{finding.status} needs evidence")
    if finding.status is Status.NOT_APPLICABLE and not (
        check.startswith("toolcert.") or check in ("chaos.recovery", "economics.cost_per_success")
    ):
        raise ContractError(f"{where}.status", f"{check} always applies")
    return finding


def _parse_receipt(value: Any, where: str) -> Receipt:
    d = _obj(value, where, Receipt)
    receipt = Receipt(
        _text(d["claim_id"], f"{where}.claim_id"),
        _name(d["type"], f"{where}.type"),
        _text(d["text"], f"{where}.text"),
        _choice(Label, d["label"], f"{where}.label"),
        _bool(d["required"], f"{where}.required"),
        _text(d["reason"], f"{where}.reason"),
        _list(d["evidence"], f"{where}.evidence", _parse_evidence),
    )
    if receipt.label is not Label.UNPROVEN and not receipt.evidence:
        raise ContractError(f"{where}.evidence", f"{receipt.label} needs evidence")
    return receipt


def _parse_action(value: Any, where: str) -> Action:
    d = _obj(value, where, Action)
    return Action(
        _name(d["tool"], f"{where}.tool"),
        _map(d["identity"], f"{where}.identity"),
        _opt(_int, d["requested"], f"{where}.requested"),
        _list(d["effect_ids"], f"{where}.effect_ids", _text),
        _list(d["call_ids"], f"{where}.call_ids", _text),
        _list(d["idempotency_keys"], f"{where}.idempotency_keys", _text),
        _choice(Status, d["status"], f"{where}.status"),
    )


def _parse_economics(value: Any, where: str) -> Economics:
    d = _obj(value, where, Economics)
    e = Economics(**{f.name: _opt(_int, d[f.name], f"{where}.{f.name}") for f in fields(Economics)})
    parts = (e.useful_microusd, e.retry_microusd, e.duplicate_microusd, e.fallback_microusd)
    if e.total_microusd is None:
        if any(part is not None for part in parts):
            raise ContractError(where, "parts are unknown when the total is unknown")
    elif any(part is None for part in parts) or sum(p or 0 for p in parts) != e.total_microusd:
        raise ContractError(where, "the four parts must add up to the total")
    known = e.total_microusd is not None and bool(e.successes)
    if (e.cost_per_success_microusd is not None) != known:
        raise ContractError(
            f"{where}.cost_per_success_microusd", "exists only with a known total and a success"
        )
    return e


def _parse_result(data: Any) -> RunResult:
    d = _obj(data, "result", RunResult)
    if d["schema_version"] != RESULT_SCHEMA:
        raise ContractError("result.schema_version", f"must be {RESULT_SCHEMA!r}")
    if d["scope_note"] != SCOPE_NOTE:
        raise ContractError("result.scope_note", "must be the standard scope note")
    sha = _text(d["run_sha256"], "result.run_sha256")
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ContractError("result.run_sha256", "must be a sha256 in lower case hex")
    result = RunResult(
        RESULT_SCHEMA,
        _text(d["engine_version"], "result.engine_version"),
        _text(d["run_id"], "result.run_id"),
        sha,
        _parse_scope(d["scope"], "result.scope"),
        _parse_agent(d["agent"], "result.agent"),
        _choice(Verdict, d["verdict"], "result.verdict"),
        SCOPE_NOTE,
        _list(d["findings"], "result.findings", _parse_finding),
        _list(d["receipts"], "result.receipts", _parse_receipt),
        _list(d["actions"], "result.actions", _parse_action),
        _parse_economics(d["economics"], "result.economics"),
    )
    _unique(result.receipts, "result.receipts", "claim_id")
    keys = [(f.check, f.subject) for f in result.findings]
    if len(set(keys)) != len(keys):
        raise ContractError("result.findings", "repeats a check")
    for check in RUN_CHECKS:
        if (check, None) not in keys:
            raise ContractError("result.findings", f"does not report {check}")
    for tool in {f.subject for f in result.findings if f.subject}:
        for name in TOOL_CHECKS:
            if (f"toolcert.{name}", tool) not in keys:
                raise ContractError("result.findings", f"does not report toolcert.{name} for {tool}")
    expected = derive_verdict(result.findings)
    if result.verdict is not expected:
        raise ContractError("result.verdict", f"must be {expected} for these findings")
    return result
