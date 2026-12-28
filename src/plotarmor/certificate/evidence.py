"""Evidence integrity. A reference counts only if `resolve_evidence` finds the record as it was cited,
and the record belongs to a run of the thing that is assessed. Otherwise its check is `not_assessed`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from plotarmor.certificate.cost import cost_checks
from plotarmor.certificate.policy import Policy
from plotarmor.contract import RunResult, Status
from plotarmor.interfaces import EventStore, RecordStore
from plotarmor.schema import (
    AgentVersion,
    Assessment,
    Check,
    ClaimName,
    ClaimResult,
    Event,
    EvidenceRef,
    EvidenceSource,
    OutcomeEconomics,
    Plane,
    RecordRef,
    RecordType,
    RunStarted,
    ToolAdded,
    Window,
    combine,
    resolve_evidence,
    sha256_of,
)
from plotarmor.schema.results import NEEDED_CHECKS, RESULTS, check_name

KINDS: dict[RecordType, Any] = {**RESULTS, RecordType.RUN_RESULT: RunResult}


class StoredEvidence:
    """Reads from the two stores. It remembers what it read, so use one for each assessment. An error
    of a store is raised: an outage is not the same as missing evidence."""

    def __init__(self, events: EventStore, records: RecordStore, org_id: str, project_id: str) -> None:
        self._events = events
        self._records = records
        self._scope = (org_id, project_id)
        self._seen_events: dict[tuple[str, int], dict[str, Any] | None] = {}
        self._seen: dict[tuple[RecordType, str], dict[str, Any] | None] = {}

    def event(self, run_id: str, seq: int) -> dict[str, Any] | None:
        if (run_id, seq) not in self._seen_events:
            self._seen_events[run_id, seq] = None
            for event in self._events.read(*self._scope, run_id, seq - 1):
                self._seen_events[run_id, event.seq] = event.to_dict()
        return self._seen_events[run_id, seq]

    def record(self, kind: RecordType, record_id: str) -> dict[str, Any] | None:
        if (kind, record_id) not in self._seen:
            found = self._records.get(*self._scope, KINDS[kind], record_id)
            self._seen[kind, record_id] = None if found is None else found.to_dict()
        return self._seen[kind, record_id]


def gap(claim: ClaimName, name: str, summary: str, missing: str, subject: str | None = None) -> Check:
    return Check(check_name(claim, name), subject, Status.NOT_ASSESSED, summary, (), (missing,))


def _absent(claim: ClaimName, checks: Sequence[Check], tools: Mapping[str, str]) -> tuple[Check, ...]:
    """The checks of the promise that are not there. ToolCert needs each of them for every tool, and
    at least one that applies."""
    there = {(check.check, check.subject): check.status for check in checks}
    if claim is not ClaimName.TOOLCERT:
        names = {name for name, _ in there}
        return tuple(
            gap(claim, name, "Nobody checked this.", f"the check {check_name(claim, name)}")
            for name in NEEDED_CHECKS[claim]
            if names and check_name(claim, name) not in names
        )
    out = []
    for tool in sorted(tools):
        mine = [there.get((check_name(claim, name), tool)) for name in NEEDED_CHECKS[claim]]
        for name, status in zip(NEEDED_CHECKS[claim], mine, strict=True):
            if status is None:
                out.append(gap(claim, name, f"{tool} was not tested for {name}.", f"the {name} check", tool))
        if set(mine) == {Status.NOT_APPLICABLE}:
            text = f"No check applies to {tool}, so it was not tested at all."
            out.append(gap(claim, "result", text, "a check that applies", tool))
    if not tools:
        out.append(gap(claim, "result", "The version has no tools to test.", "a tool"))
    return tuple(out)


def unsupported(assessment: Assessment, evidence: EvidenceSource) -> tuple[str, ...]:
    """What the stored records do not support. Empty: every reference leads to its record. Ask this
    before an assessment from anywhere else is stored, signed or shown."""
    return tuple(
        dict.fromkeys(
            f"{check.check}: {text}"
            for claim, kept in zip(assessment.claims, supported(assessment, evidence), strict=True)
            for check in kept.checks
            if check not in claim.checks
            for text in check.missing
        )
    )


def supported(assessment: Assessment, evidence: EvidenceSource) -> tuple[ClaimResult, ...]:
    """The claims, as far as the evidence supports them."""
    integrity = Integrity(evidence, Assessed.of(assessment))
    return tuple(integrity.claim(claim) for claim in assessment.claims)


@dataclass(frozen=True, slots=True)
class Assessed:
    """What the evidence must be about. `tools` maps a tool to the hash of its definition."""

    org_id: str
    project_id: str
    plane: Plane
    agent: AgentVersion
    tools: Mapping[str, str]
    run_ids: frozenset[str]
    policy: Policy
    window: Window | None = None

    @classmethod
    def of(cls, assessment: Assessment) -> Assessed:
        a = assessment
        tools = {tool.name: tool.definition_sha256 for tool in a.tools}
        policy, runs = Policy.from_dict(a.limits), frozenset(a.run_ids)
        return cls(a.org_id, a.project_id, a.plane, a.agent, tools, runs, policy, a.window)


class Integrity:
    """Checks references against the stored records."""

    def __init__(self, evidence: EvidenceSource, about: Assessed) -> None:
        self._evidence = evidence
        self._about = about
        self._runs: dict[tuple[str, str | None], str | None] = {}

    def claim(self, claim: ClaimResult) -> ClaimResult:
        """The claim, with every check that its evidence does not support as `not_assessed`."""
        about, name = self._about, claim.claim
        checks = [self._check(name, check) for check in claim.checks]
        if claim.records:
            checks += _absent(name, checks, about.tools)
        elif claim.status is not Status.NOT_ASSESSED:
            text = "The claim does not say which stored result it comes from."
            checks.append(gap(name, "record", text, "the stored result"))
        for ref in claim.records:
            found = resolve_evidence(ref, self._evidence, about.org_id, about.project_id)
            if isinstance(found, str):
                checks.append(gap(name, "record", "A record behind this claim cannot be found.", found))
                continue
            if ref.record_type is RecordType.PASSPORT and not self._has_all_events(found):
                text = "The events of a run behind this claim are not those that were checked."
                checks.append(gap(name, "record", text, f"the events of {ref.record_id} as they were"))
            if claim.headline not in (None, found.get("headline", claim.headline)):
                text = "The words of the claim are not those of its stored result."
                checks.append(gap(name, "record", text, "the words of the stored result"))
            for check in self._reported(ref, name, found):
                same = [c for c in checks if (c.check, c.subject) == (check.check, check.subject)]
                if check not in claim.checks and all(c.status is not Status.NOT_ASSESSED for c in same):
                    text = f"The stored result says {check.status} for {check.check}, and the claim does not."
                    checks.append(gap(name, "record", text, "a claim that says what its result says"))
        status = combine(check.status for check in checks)
        said = claim.headline
        if said is not None and checks != list(claim.checks):  # it speaks of a result that does not hold
            said = next(check for check in checks if check.status is status).summary
        return replace(claim, status=status, checks=tuple(checks), headline=said)

    def _has_all_events(self, passport: dict[str, Any]) -> bool:
        """A check cites single values. The passport has the hash of everything that the run recorded."""
        found = [self._evidence.event(passport["run_id"], seq) for seq in range(1, passport["last_seq"] + 1)]
        there = [event for event in found if event is not None]
        return sha256_of(there) == passport["events_sha256"]

    def _reported(self, ref: RecordRef, name: ClaimName, record: dict[str, Any]) -> list[Check]:
        """The checks that a stored result holds, or gives."""
        if ref.record_type is RecordType.ECONOMICS and name is ClaimName.ECONOMICS:
            return list(cost_checks(OutcomeEconomics.from_dict(record), self._about.policy))
        if ref.record_type in (RecordType.CLAIM_REPORT, RecordType.RECEIPT_REPORT, RecordType.DRIFT):
            return [Check.from_dict(check) for check in record["checks"]]
        return []

    def _check(self, name: ClaimName, check: Check) -> Check:
        if check.status is Status.NOT_ASSESSED:
            return check
        tool = check.subject if name is ClaimName.TOOLCERT else None
        found = [(ref, self.problem(ref, name, tool)) for ref in check.evidence]
        problems = tuple(dict.fromkeys(why for _, why in found if why is not None))
        if name is not ClaimName.TOOLCERT and check.status is Status.NOT_APPLICABLE:
            problems += ("a result: only a tool check can be declared not applicable",)
        if not problems:
            return check
        kept = tuple(ref for ref, why in found if why is None)
        summary = f"The evidence does not support this result. It was: {check.summary}"
        return replace(check, status=Status.NOT_ASSESSED, summary=summary, evidence=kept, missing=problems)

    def problem(self, ref: EvidenceRef, name: ClaimName, tool: str | None = None) -> str | None:
        """What is wrong with a reference, or None. `tool` is the tool that a tool check is about."""
        found = resolve_evidence(ref, self._evidence, self._about.org_id, self._about.project_id)
        if isinstance(found, str):
            return found
        if ref.record_type is RecordType.TOOL_DEFINITION and ref.record_id not in self._about.tools.values():
            return f"tool_definition {ref.record_id}, which is not one of the assessed tools"
        for run_id in [ref.run_id] if ref.run_id is not None else found.get("run_ids", []):
            if why := self._run_problem(run_id, name, tool):
                return why
        return None

    def _run_problem(self, run_id: str, name: ClaimName, tool: str | None) -> str | None:
        # ToolCert tests a tool, not the agent: its runs must have used the assessed definition.
        toolcert = name is ClaimName.TOOLCERT
        key = (run_id, tool or "") if toolcert else (run_id, None)
        if key not in self._runs:
            self._runs[key] = self._find_run_problem(run_id, toolcert, tool)
        return self._runs[key]

    def _definitions(self, run_id: str) -> set[tuple[str, str]]:
        """Every tool that the run had, also one that was added while it ran."""
        out: set[tuple[str, str]] = set()
        seq = 1
        while (event := self._evidence.event(run_id, seq)) is not None:
            if event["body"]["kind"] in ("run_started", "tool_added"):
                body = Event.from_dict(event).body
                tools = body.tools if isinstance(body, RunStarted) else ()
                tools = (body.tool,) if isinstance(body, ToolAdded) else tools
                out |= {(tool.name, tool.digest()) for tool in tools}
            seq += 1
        return out

    def _start(self, run_id: str) -> tuple[Event, RunStarted] | None:
        first = self._evidence.event(run_id, 1)
        if first is None:
            return None
        event = Event.from_dict(first)
        assert isinstance(event.body, RunStarted)  # an event 1 is always the start
        return event, event.body

    def _find_run_problem(self, run_id: str, toolcert: bool, tool: str | None) -> str | None:
        about, start = self._about, self._start(run_id)
        if start is None:
            return f"the start of {run_id}, without which nobody knows what ran"
        event, body = start
        context = body.context
        if (context.org_id, context.project_id) != (about.org_id, about.project_id):
            return f"the start of {run_id}, without which nobody knows what ran"
        if run_id not in about.run_ids and context.root_run_id not in about.run_ids:
            return f"{run_id} in the list of assessed runs"
        if context.plane is not about.plane:
            return f"a {about.plane} run: {run_id} is from {context.plane}"
        if toolcert:
            had = {digest for name, digest in self._definitions(run_id) if name == tool}
            if tool is not None and had != {about.tools.get(tool)}:
                return f"a test of this definition of {tool}: {run_id} used another one"
            return None
        if event.at_ms is None:
            return f"the time at which {run_id} started, so nobody knows if the limits were set before"
        if event.at_ms < about.policy.set_at_ms:
            return f"limits that were set before {run_id} started"
        # In production other tools are drift, which has its own check.
        if about.plane is Plane.BUILD and not self._definitions(run_id) <= set(about.tools.items()):
            return f"a run with the assessed tools: {run_id} had other ones"
        if context.root_run_id is not None:  # a sub-agent: the first run has the assessed version
            root = self._start(context.root_run_id)
            if root is None:
                return f"the start of {context.root_run_id}, without which nobody knows what ran"
            return self._version_problem(context.root_run_id, *root)
        return self._version_problem(run_id, event, body)

    def _version_problem(self, run_id: str, event: Event, body: RunStarted) -> str | None:
        about, agent = self._about, body.context.agent
        at_ms, window = event.at_ms, about.window
        if window and (at_ms is None or not window.from_ms <= at_ms < window.to_ms):
            return f"a run in the window: {run_id} started outside it"
        # In production another model or prompt under the same version is drift, not a wrong run.
        same = agent == about.agent
        if about.plane is Plane.PRODUCTION:
            same = (agent.name, agent.version) == (about.agent.name, about.agent.version)
        return None if same else f"a run of this agent version: {run_id} ran another one"
