"""The contracts that the parts of PlotArmor share. docs/architecture.md explains them.

`plotarmor.contract` holds the older contract of the referee: `Run`, `Finding` and `RunResult`.
"""

from plotarmor.contract import ContractError, Request
from plotarmor.schema.action import (
    ActionRecord,
    ActionState,
    Attempt,
    Claim,
    ClaimOutcome,
    ConfirmedBy,
    ExternalAction,
    NoIdentity,
)
from plotarmor.schema.base import Record, sha256_of
from plotarmor.schema.events import (
    Body,
    Decision,
    Delegation,
    ErrorInfo,
    Event,
    FaultApplied,
    Message,
    ModelUsage,
    Payload,
    PayloadState,
    ResultStatus,
    Role,
    RunEnded,
    RunOutcome,
    RunStarted,
    ShieldDecision,
    ToolCall,
    ToolResult,
)
from plotarmor.schema.faults import FaultKind, FaultPhase, FaultPlan, FaultSpec
from plotarmor.schema.run import AgentVersion, Mode, Plane, RunContext
from plotarmor.schema.tool import (
    ErrorMeaning,
    Idempotency,
    OnFailure,
    Pagination,
    ReadBack,
    SideEffectKind,
    ToolDef,
)

__all__ = [
    "ActionRecord", "ActionState", "AgentVersion", "Attempt", "Body", "Claim",
    "ClaimOutcome", "ConfirmedBy", "ContractError", "Decision", "Delegation", "ErrorInfo", "ErrorMeaning",
    "Event", "ExternalAction", "FaultApplied", "FaultKind", "FaultPhase", "FaultPlan", "FaultSpec",
    "Idempotency", "Message", "Mode", "ModelUsage", "NoIdentity", "OnFailure", "Pagination",
    "Payload", "PayloadState", "Plane", "ReadBack", "Record", "Request", "ResultStatus", "Role",
    "RunContext", "RunEnded", "RunOutcome", "RunStarted", "ShieldDecision", "SideEffectKind",
    "ToolCall", "ToolDef", "ToolResult", "sha256_of",
]  # fmt: skip
