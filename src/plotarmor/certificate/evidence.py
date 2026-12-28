"""Evidence integrity. A reference counts only if the record is stored, still holds the cited value,
and belongs to a run of the thing that is assessed. Otherwise its check is `not_assessed`."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from plotarmor.contract import RunResult, Status
from plotarmor.interfaces import EventStore, RecordStore
from plotarmor.schema import (
    ActionReceipt,
    AgentVersion,
    Check,
    ClaimName,
    ClaimReceipt,
    ClaimResult,
    ContractError,
    Event,
    EvidenceRef,
    OutcomeEconomics,
    Plane,
    PriceTable,
    RecordType,
    RunStarted,
    ToolDef,
    Window,
    combine,
    sha256_of,
)

KINDS: dict[RecordType, Any] = {
    RecordType.RUN_RESULT: RunResult,
    RecordType.ACTION_RECEIPT: ActionReceipt,
    RecordType.CLAIM_RECEIPT: ClaimReceipt,
    RecordType.ECONOMICS: OutcomeEconomics,
    RecordType.PRICE_TABLE: PriceTable,
    RecordType.TOOL_DEFINITION: ToolDef,
}


class Evidence(Protocol):
    """The stored records of one project, in their JSON form. None: it is not stored."""

    def event(self, run_id: str, seq: int) -> dict[str, Any] | None: ...

    def record(self, kind: RecordType, record_id: str) -> dict[str, Any] | None: ...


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


def record_id(kind: RecordType, record: Mapping[str, Any]) -> str:
    """The id under which a reference names this record."""
    if kind is RecordType.EVENT:
        return str(record["seq"])
    if kind in (RecordType.PRICE_TABLE, RecordType.TOOL_DEFINITION):
        return sha256_of(record)
    name = {
        RecordType.RUN_RESULT: "run_id",
        RecordType.ACTION_RECEIPT: "receipt_id",
        RecordType.CLAIM_RECEIPT: "receipt_id",
        RecordType.ECONOMICS: "economics_id",
    }[kind]
    return str(record[name])


def scope_of(kind: RecordType, record: Mapping[str, Any]) -> tuple[str, str] | None:
    """None for a price table and a tool definition, which name no tenant."""
    if kind in (RecordType.PRICE_TABLE, RecordType.TOOL_DEFINITION):
        return None
    holder = {RecordType.RUN_RESULT: "scope", RecordType.ACTION_RECEIPT: "action"}.get(kind)
    where = record[holder] if holder else record
    return where["org_id"], where["project_id"]


@dataclass(frozen=True, slots=True)
class Assessed:
    """What the evidence must be about. `tools` maps a tool to the hash of its definition."""

    org_id: str
    project_id: str
    plane: Plane
    agent: AgentVersion
    tools: Mapping[str, str]
    run_ids: frozenset[str]
    limits_set_at_ms: int
    window: Window | None = None


class Integrity:
    """Checks references against the stored records."""

    def __init__(self, evidence: Evidence, about: Assessed) -> None:
        self._evidence = evidence
        self._about = about
        self._runs: dict[tuple[str, str | None], str | None] = {}

    def claim(self, name: ClaimName, checks: tuple[Check, ...]) -> ClaimResult:
        """The claim, with every check that its evidence does not support as `not_assessed`."""
        kept = tuple(self.check(name, check) for check in checks)
        return ClaimResult(name, combine(check.status for check in kept), kept)

    def check(self, name: ClaimName, check: Check) -> Check:
        if check.status is Status.NOT_ASSESSED:
            return check
        tool = check.subject if name is ClaimName.TOOLCERT else None
        broken = [(ref, self.problem(ref, name, tool)) for ref in check.evidence]
        problems = tuple(dict.fromkeys(why for _, why in broken if why is not None))
        if name is not ClaimName.TOOLCERT and check.status is Status.NOT_APPLICABLE:
            problems += ("a result: only a tool check can be declared not applicable",)
        if not problems:
            return check
        kept = tuple(ref for ref, why in broken if why is None)
        summary = f"The evidence does not support this result. It was: {check.summary}"
        return replace(
            check, status=Status.NOT_ASSESSED, summary=summary, evidence=kept, missing=problems
        )

    def problem(self, ref: EvidenceRef, name: ClaimName, tool: str | None = None) -> str | None:
        """What is wrong with a reference, or None. `tool` is the tool that a tool check is about."""
        what = f"{ref.record_type} {ref.record_id}"
        if ref.record_type is RecordType.EVENT:
            if ref.run_id is None or not _is_seq(ref.record_id):
                return f"{what}, which names no event of a run"
            what = f"event {ref.record_id} of {ref.run_id}"
            record = self._evidence.event(ref.run_id, int(ref.record_id))
        else:
            record = self._evidence.record(ref.record_type, ref.record_id)
        if record is None:
            return f"{what}, which is not stored"
        if record_id(ref.record_type, record) != ref.record_id or record.get("run_id") != ref.run_id:
            return f"{what}, because another record is stored in its place"
        if scope_of(ref.record_type, record) not in (None, (self._about.org_id, self._about.project_id)):
            return f"{what}, which is not stored"  # the same words as for a record that is not there
        try:
            ref.verify(record)
        except ContractError as exc:
            return f"{what}, because {exc}"
        if ref.record_type is RecordType.TOOL_DEFINITION and ref.record_id not in self._about.tools.values():
            return f"{what}, which is not one of the assessed tools"
        about = [ref.run_id] if ref.run_id is not None else record.get("run_ids", [])
        for run_id in about:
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

    def _find_run_problem(self, run_id: str, toolcert: bool, tool: str | None) -> str | None:
        about = self._about
        first = self._evidence.event(run_id, 1)
        if first is None:
            return f"the start of {run_id}, without which nobody knows what ran"
        event = Event.from_dict(first)
        assert isinstance(event.body, RunStarted)  # an event 1 is always the start
        context = event.body.context
        if run_id not in about.run_ids and context.root_run_id not in about.run_ids:
            return f"{run_id} in the list of assessed runs"
        if context.plane is not about.plane:
            return f"a {about.plane} run: {run_id} is from {context.plane}"
        if toolcert:
            had = {item.name: item.digest() for item in event.body.tools}
            if tool is not None and had.get(tool) != about.tools.get(tool):
                return f"a test of this definition of {tool}: {run_id} used another one"
            return None
        if event.at_ms < about.limits_set_at_ms:
            return f"limits that were set before {run_id} started"
        # In production other tools are drift, which has its own check.
        used = {(item.name, item.digest()) for item in event.body.tools}
        if about.plane is Plane.BUILD and not used <= set(about.tools.items()):
            return f"a run with the assessed tools: {run_id} had other ones"
        if context.root_run_id is not None:  # a sub-agent: the first run has the assessed version
            return self._first_run_problem(context.root_run_id)
        return self._version_problem(run_id, event, context.agent)

    def _first_run_problem(self, run_id: str) -> str | None:
        first = self._evidence.event(run_id, 1)
        if first is None:
            return f"the start of {run_id}, without which nobody knows what ran"
        event = Event.from_dict(first)
        assert isinstance(event.body, RunStarted)
        return self._version_problem(run_id, event, event.body.context.agent)

    def _version_problem(self, run_id: str, event: Event, agent: AgentVersion) -> str | None:
        about = self._about
        if about.window and not about.window.from_ms <= event.at_ms < about.window.to_ms:
            return f"a run in the window: {run_id} started outside it"
        # In production another model or prompt under the same version is drift, not a wrong run.
        same = agent == about.agent
        if about.plane is Plane.PRODUCTION:
            same = (agent.name, agent.version) == (about.agent.name, about.agent.version)
        return None if same else f"a run of this agent version: {run_id} ran another one"


def _is_seq(text: str) -> bool:
    return re.fullmatch(r"[1-9][0-9]{0,15}", text) is not None
