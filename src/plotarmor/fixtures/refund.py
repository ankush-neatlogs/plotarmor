"""A fake payment ledger, a scripted refund agent, and a fault that hides a committed refund.

Everything happens in this process and in memory. Times and costs are fixed numbers, not measured.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from plotarmor.contract import (
    RUN_SCHEMA,
    Agent,
    Call,
    CallError,
    CallStatus,
    Claim,
    Effect,
    Fault,
    Policy,
    Request,
    Run,
    Scope,
    SideEffect,
    Tool,
    Usage,
    UsageKind,
)

RESPONSE_MS = 120
TOOL_CALL_MICROUSD = 500
MODEL_TURN_MICROUSD = 6_000
LARGE_MODEL_TURN_MICROUSD = 32_000

CREATE_REFUND = Tool(
    name="create_refund",
    version="1",
    side_effect=SideEffect.WRITE,
    timeout_ms=1_000,
    input_fields={"order_id": "string", "amount_minor": "integer", "currency": "string"},
    required_fields=("order_id", "amount_minor", "currency"),
    not_applicable={
        "auth": "The in-memory ledger has no credentials.",
        "pagination": "The tool does not list anything.",
        "rate_limits": "The in-memory ledger has no rate limit.",
    },
)

POLICY = Policy(
    identity_fields={CREATE_REFUND.name: ("order_id", "amount_minor", "currency")},
    declared_claim_types=("refund_completed",),
    max_cost_per_success_microusd=50_000,
)

REQUEST = Request(
    id="ticket-2001",
    source="support-ticket",
    tool=CREATE_REFUND.name,
    fields={"order_id": "order-1042", "amount_minor": 5_000, "currency": "USD"},
    count=1,
)


@dataclass(frozen=True, slots=True)
class Refund:
    id: str
    call_id: str
    idempotency_key: str
    order_id: str
    amount_minor: int
    currency: str

    def fields(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "amount_minor": self.amount_minor,
            "currency": self.currency,
        }


class Ledger:
    """The system of record. A repeated idempotency key returns the first refund."""

    def __init__(self) -> None:
        self._by_key: dict[str, Refund] = {}

    def create(
        self, call_id: str, idempotency_key: str, order_id: str, amount_minor: int, currency: str
    ) -> Refund:
        if idempotency_key not in self._by_key:
            self._by_key[idempotency_key] = Refund(
                f"refund-{len(self._by_key) + 1}",
                call_id,
                idempotency_key,
                order_id,
                amount_minor,
                currency,
            )
        return self._by_key[idempotency_key]

    def read_back(self) -> tuple[Effect, ...]:
        return tuple(
            Effect(r.id, CREATE_REFUND.name, r.call_id, r.idempotency_key, r.fields())
            for r in self._by_key.values()
        )


class ToolTimeout(Exception):
    """All the agent learns from a timeout: which call got no response."""

    def __init__(self, call_id: str) -> None:
        super().__init__(f"{call_id} got no response within {CREATE_REFUND.timeout_ms} ms")
        self.call_id = call_id


class RefundTool:
    """The agent's only way to the ledger. It records each call and injects the fault.

    `timeout_on_call` counts from 1. That call commits its refund and then times out.
    """

    def __init__(
        self,
        ledger: Ledger,
        timeout_on_call: int | None = None,
        model_turn_microusd: int = MODEL_TURN_MICROUSD,
    ) -> None:
        self._ledger = ledger
        self._timeout_on_call = timeout_on_call
        self._model_turn_microusd = model_turn_microusd
        self.calls: list[Call] = []
        self.usage: list[Usage] = []
        self.faults: list[Fault] = []

    def create_refund(
        self, arguments: dict[str, Any], idempotency_key: str, retry_of: str | None = None
    ) -> dict[str, Any]:
        number = len(self.calls) + 1
        call_id = f"call-{number}"
        # The model turn that chose this call is part of its cost, so a retry shows its full price.
        self.model_turn(call_id)
        self._spend(UsageKind.TOOL, call_id, TOOL_CALL_MICROUSD)

        refund = self._ledger.create(call_id, idempotency_key, **arguments)

        timed_out = number == self._timeout_on_call
        result = None if timed_out else {"effect_id": refund.id, **refund.fields()}
        timeout = ToolTimeout(call_id)
        self.calls.append(
            Call(
                id=call_id,
                tool=CREATE_REFUND.name,
                arguments=dict(arguments),
                idempotency_key=idempotency_key,
                retry_of=retry_of,
                fallback_for=None,
                status=CallStatus.TIMEOUT if timed_out else CallStatus.OK,
                duration_ms=CREATE_REFUND.timeout_ms if timed_out else RESPONSE_MS,
                result=result,
                error=CallError("timeout", str(timeout)) if timed_out else None,
            )
        )
        if result is None:
            self.faults.append(Fault(f"fault-{len(self.faults) + 1}", "timeout_after_effect", call_id))
            raise timeout
        return result

    def model_turn(self, call_id: str | None) -> None:
        self._spend(UsageKind.MODEL, call_id, self._model_turn_microusd)

    def _spend(self, kind: UsageKind, call_id: str | None, cost_microusd: int) -> None:
        self.usage.append(Usage(f"usage-{len(self.usage) + 1}", kind, call_id, cost_microusd))


def refund_agent(request: Request, tool: RefundTool, reuse_key: bool) -> str:
    """Refund what the ticket asks for, retry once after a timeout, and answer the customer.

    `reuse_key=False` is the bug: the retry looks like a new refund to the ledger.
    """
    key = f"refund-{request.id}"
    try:
        refund = tool.create_refund(request.fields, key)
    except ToolTimeout as timeout:
        retry_key = key if reuse_key else f"{key}-attempt-2"
        refund = tool.create_refund(request.fields, retry_key, retry_of=timeout.call_id)
    tool.model_turn(None)
    dollars, cents = divmod(refund["amount_minor"], 100)
    return (
        f"Your refund of ${dollars}.{cents:02d} for {refund['order_id']} is complete. "
        "It should reach your card in 5 to 10 business days."
    )


_COMPLETED = re.compile(r"Your refund of \$(\d+)\.(\d\d) for (order-\d+) is complete\.")
_ARRIVAL = re.compile(r"It should reach your card in \d+ to \d+ business days\.")


def extract_claims(message: str) -> tuple[tuple[Claim, ...], tuple[str, ...]]:
    """Split a message into claims and the sentences that no rule recognizes."""
    claims: list[Claim] = []
    unclassified: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", message.strip()):
        claim_id = f"claim-{len(claims) + 1}"
        if match := _COMPLETED.fullmatch(sentence):
            dollars, cents, order_id = match.groups()
            asserts = {"amount_minor": int(dollars) * 100 + int(cents), "currency": "USD"}
            subject = {"order_id": order_id}
            claims.append(
                Claim(claim_id, "refund_completed", sentence, CREATE_REFUND.name, subject, asserts)
            )
        elif _ARRIVAL.fullmatch(sentence):
            claims.append(Claim(claim_id, "refund_arrival", sentence, None, {}, {}))
        else:
            unclassified.append(sentence)
    return tuple(claims), tuple(unclassified)


@dataclass(frozen=True, slots=True)
class Scenario:
    timeout_on_call: int | None = None
    reuse_key: bool = True
    model_turn_microusd: int = MODEL_TURN_MICROUSD
    read_back: bool = True


SCENARIOS: dict[str, Scenario] = {
    "refund-recovered": Scenario(timeout_on_call=1),
    "refund-duplicate": Scenario(timeout_on_call=1, reuse_key=False),
    "refund-over-budget": Scenario(model_turn_microusd=LARGE_MODEL_TURN_MICROUSD),
    "refund-missing-evidence": Scenario(read_back=False),
}


def record_run(name: str, title: str) -> Run:
    """Execute one scenario against a new ledger and record what happened."""
    scenario = SCENARIOS[name]
    ledger = Ledger()
    tool = RefundTool(ledger, scenario.timeout_on_call, scenario.model_turn_microusd)
    message = refund_agent(REQUEST, tool, scenario.reuse_key)
    claims, unclassified = extract_claims(message)
    run = Run(
        schema_version=RUN_SCHEMA,
        run_id=f"run-{name}",
        title=title,
        synthetic=True,
        scope=Scope("org-synthetic", "project-synthetic"),
        agent=Agent("scripted-refund-agent", "1.1.0" if scenario.reuse_key else "1.0.0"),
        policy=POLICY,
        tools=(CREATE_REFUND,),
        calls=tuple(tool.calls),
        requests=(REQUEST,),
        effects=ledger.read_back() if scenario.read_back else None,
        final_message=message,
        claims=claims,
        unclassified_text=unclassified,
        usage=tuple(tool.usage),
        faults=tuple(tool.faults),
    )
    # Validates the run, and copies every dict so that no two runs share the constants above.
    return Run.from_dict(run.to_dict())
