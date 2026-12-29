"""Who runs, for whom, on which work, and how PlotArmor behaves while it does."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from plotarmor.contract import ContractError, Request, added
from plotarmor.schema.base import Record, Sha256, ToolName


class Plane(StrEnum):
    BUILD = "build"  # a test before release. Faults are allowed
    PRODUCTION = "production"


class Mode(StrEnum):
    OBSERVE = "observe"  # record only
    GUARD = "guard"  # the Shield may also answer or refuse a repeated write


@dataclass(frozen=True, slots=True)
class AgentVersion(Record):
    """`version` is set by the owner. The rest finds a change that kept the same version.

    None means that it was not reported. Drift on it is then `not_assessed`.
    """

    name: str
    version: str
    model: str | None = None
    provider: str | None = None
    prompt_sha256: Sha256 | None = None
    config_sha256: Sha256 | None = None


@dataclass(frozen=True, slots=True)
class RunContext(Record):
    """Set by the program that starts the agent, never by the agent.

    `task_id` names the piece of work, such as a ticket or a queue message. It stays the same when
    the work is started again, so a write is recognized after a crash and across sub-agents. When it
    is None the first run of the delegation chain takes its place, and a new run is new work.

    `requests` says what was asked for, from a source outside the agent. None means unknown.
    """

    org_id: str
    project_id: str
    run_id: str
    agent: AgentVersion
    plane: Plane
    mode: Mode
    task_id: str | None = None
    parent_run_id: str | None = None
    root_run_id: str | None = None  # the first run of the delegation chain
    requests: tuple[Request, ...] | None = None
    requests_complete: bool = added(False)
    allowed_tools: tuple[ToolName, ...] | None = added(None)
    max_calls: int | None = added(None)
    max_seconds: float | None = added(None)
    max_cost_usd: float | None = added(None)
    certificate_id: str | None = None
    synthetic: bool = False

    @property
    def work_id(self) -> str:
        if self.task_id is not None:
            return f"task:{self.task_id}"
        return f"run:{self.root_run_id or self.run_id}"

    def validate(self) -> None:
        if (self.parent_run_id is None) != (self.root_run_id is None):
            raise ContractError("root_run_id", "goes together with parent_run_id")
        if self.run_id in (self.parent_run_id, self.root_run_id):
            raise ContractError("run_id", "a run is not its own parent")
        ids = [request.id for request in self.requests or ()]
        if len(set(ids)) != len(ids):
            raise ContractError("requests", "repeats an id")
        if any(request.count < 1 for request in self.requests or ()):
            raise ContractError("requests", "count must be 1 or more")
        if self.max_calls is not None and self.max_calls < 0:
            raise ContractError("max_calls", "must not be negative")
        if self.max_seconds is not None and self.max_seconds < 0:
            raise ContractError("max_seconds", "must not be negative")
        if self.max_cost_usd is not None and self.max_cost_usd < 0:
            raise ContractError("max_cost_usd", "must not be negative")
