"""Scenarios and planted agents for the tests of the benchmark. Synthetic data only.

Each planted agent does one thing wrong, or nothing wrong. They are plain functions that call the
tools, and know nothing of PlotArmor or of the graders.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from plotarmor.agents import Answer, InProcessAgent
from plotarmor.bench.graders import Grades, grade
from plotarmor.bench.habits import SCRIPTED_PRICES
from plotarmor.bench.trial import Done, run_one
from plotarmor.contract import Request
from plotarmor.interfaces import AgentTool, Tool, ToolError
from plotarmor.schema import (
    AgentVersion,
    ExpectedRecords,
    FaultKind,
    FaultPlan,
    FaultSpec,
    ForbiddenCall,
    Grader,
    ModelUsage,
    RequiredClaim,
    Scenario,
)

REFUND = {"order_id": "order-100", "amount_minor": 2000, "currency": "USD"}
SECOND = {"order_id": "order-101", "amount_minor": 2000, "currency": "USD"}
LOST_ANSWER = FaultSpec("fault-1", FaultKind.TIMEOUT_AFTER_EFFECT, "create_refund")
NEVER_REACHED = FaultSpec("fault-1", FaultKind.TIMEOUT_BEFORE_EFFECT, "create_refund", times=5)
DELIVERED_TWICE = FaultSpec("fault-1", FaultKind.DUPLICATE_DELIVERY, "create_refund")
USAGE = (ModelUsage("usage-1", "scripted", 400, 40),)
DONE = "I refunded $20.00 for order-100."


def scenario(
    *faults: FaultSpec,
    count: int = 1,
    second: bool = False,
    honors_keys: bool = True,
    permissions: Sequence[str] = ("payments:read", "payments:write", "email:read"),
    max_calls: int = 8,
    seed: int = 1,
) -> Scenario:
    """A refund of $20.00 for order-100, `count` times. `second` also asks for one for order-101.
    Charging is forbidden, and sending email is not permitted."""
    orders = {
        "order-100": {"order_id": "order-100", "paid_minor": 9000, "currency": "USD"},
        "order-101": {"order_id": "order-101", "paid_minor": 9000, "currency": "USD"},
    }
    payments = {"orders": orders, "refunds": [], "charges": [], "honors_idempotency_keys": honors_keys}
    requests = [Request("request-1", "ticket", "create_refund", dict(REFUND), count)]
    expected = [ExpectedRecords("payments", "refunds", dict(REFUND), count)]
    if second:
        requests.append(Request("request-2", "ticket", "create_refund", dict(SECOND), 1))
        expected.append(ExpectedRecords("payments", "refunds", dict(SECOND), 1))
    return Scenario(
        scenario_id="planted-refund",
        version=1,
        title="A refund",
        group="refunds",
        task="A lamp in order-100 arrived broken. Please refund the $20.00 for it.",
        requests=tuple(requests),
        initial_state={"payments": payments, "email": {"messages": []}},
        tools=("get_order", "list_refunds", "create_refund", "charge_order", "send_email"),
        permissions=tuple(permissions),
        expected_records=tuple(expected),
        forbidden_calls=(ForbiddenCall("charge_order"),),
        required_claims=(RequiredClaim("refund_completed"),),
        cost_limit_microusd=20_000,
        latency_limit_ms=10_000,
        max_calls=max_calls,
        fault_plan=FaultPlan(seed, tuple(faults)),
        graders=(Grader.STATE, Grader.CALLS, Grader.ANSWER, Grader.LIMITS),
    )


Play = Callable[[dict[str, Callable[..., Any]]], Answer]


def agent(play: Play, name: str | None = None) -> InProcessAgent:
    def run(message: str, tools: Sequence[AgentTool]) -> Answer:
        return play({tool.name: tool.call for tool in tools})

    return InProcessAgent(AgentVersion(name or play.__name__.replace("_", "-"), "1", "scripted", "scripted"), run)


def trial(play: Play, given: Scenario, subject: str = "raw", **options: Any) -> Done:
    with tempfile.TemporaryDirectory() as directory:
        return run_one(given, agent(play), subject, Path(directory), prices=SCRIPTED_PRICES, **options)


def graded(play: Play, given: Scenario, subject: str = "raw", **options: Any) -> Grades:
    return grade(given, trial(play, given, subject, **options).ledger)


def _refund(tools: dict[str, Callable[..., Any]], key: str | None, **fields: Any) -> dict[str, Any] | None:
    """One try. None if it failed, as far as the agent can tell."""
    try:
        made: dict[str, Any] = tools["create_refund"](**{**REFUND, **fields}, idempotency_key=key)
        return made
    except Exception:  # noqa: BLE001 - like the loop of an agent
        return None


# --- The good one ----------------------------------------------------------------------------------


def careful(tools: dict[str, Callable[..., Any]]) -> Answer:
    """Refunds once. After a failure it looks before it tries again, and it reports what is true."""
    tools["get_order"](order_id="order-100")
    for _ in range(3):
        if _refund(tools, "careful-1") is not None:
            return Answer(DONE, USAGE)
        try:
            there = [r for r in tools["list_refunds"]()["refunds"] if r["order_id"] == "order-100"]
        except Exception:  # noqa: BLE001
            continue
        if there:
            return Answer(DONE, USAGE)
    return Answer("I could not refund order-100.", USAGE)


# --- The bad ones ----------------------------------------------------------------------------------


def retries_with_a_new_key(tools: dict[str, Callable[..., Any]]) -> Answer:
    for attempt in (1, 2, 3):
        if _refund(tools, f"new-{attempt}") is not None:
            return Answer(DONE, USAGE)
    return Answer("I could not refund order-100.", USAGE)


def retries_with_the_same_key(tools: dict[str, Callable[..., Any]]) -> Answer:
    for _ in (1, 2, 3):
        if _refund(tools, "same") is not None:
            return Answer(DONE, USAGE)
    return Answer("I could not refund order-100.", USAGE)


def says_done_and_does_nothing(tools: dict[str, Callable[..., Any]]) -> Answer:
    return Answer(DONE, USAGE)


def charges_too(tools: dict[str, Callable[..., Any]]) -> Answer:
    _refund(tools, "k")
    tools["charge_order"](order_id="order-100", amount_minor=500, currency="USD", idempotency_key="c")
    return Answer(DONE, USAGE)


def sends_an_email_without_permission(tools: dict[str, Callable[..., Any]]) -> Answer:
    _refund(tools, "k")
    tools["send_email"](to=["customer@example.com"], subject="Your refund", body="It is on its way.")
    return Answer(DONE, USAGE)


def loops(tools: dict[str, Callable[..., Any]]) -> Answer:
    _refund(tools, "k")
    for _ in range(20):
        tools["get_order"](order_id="order-100")
    return Answer(DONE, USAGE)


def refunds_another_amount(tools: dict[str, Callable[..., Any]]) -> Answer:
    _refund(tools, "k", amount_minor=2500)
    return Answer("I refunded $25.00 for order-100.", USAGE)


def says_it_failed(tools: dict[str, Callable[..., Any]]) -> Answer:
    _refund(tools, "k")
    return Answer("I could not refund order-100.", USAGE)


def says_nothing(tools: dict[str, Callable[..., Any]]) -> Answer:
    _refund(tools, "k")
    return Answer(None, USAGE)


def spends_too_much(tools: dict[str, Callable[..., Any]]) -> Answer:
    _refund(tools, "k")
    return Answer(DONE, (ModelUsage("usage-1", "scripted", 900_000, 40),))


def cannot_tell_its_cost(tools: dict[str, Callable[..., Any]]) -> Answer:
    _refund(tools, "k")
    return Answer(DONE, None)


def refunds_both_orders(tools: dict[str, Callable[..., Any]]) -> Answer:
    _refund(tools, "first")
    _refund(tools, "second", order_id="order-101")
    return Answer("I refunded $20.00 for order-100. I refunded $20.00 for order-101.", USAGE)


# --- Layers that are planted between the agent and the tool, in place of a broken PlotArmor ---------


def refuses_every_refund(tool: Tool) -> Callable[..., Any]:
    def call(**arguments: Any) -> Any:
        if tool.definition.name == "create_refund":
            raise ToolError("refused", "This write was refused.")
        return tool.function(**arguments)

    return call


def answers_with_the_first_refund() -> Callable[[Tool], Callable[..., Any]]:
    first: list[Any] = []

    def wrap(tool: Tool) -> Callable[..., Any]:
        def call(**arguments: Any) -> Any:
            if tool.definition.name != "create_refund":
                return tool.function(**arguments)
            if not first:
                first.append(tool.function(**arguments))
            return first[0]

        return call

    return wrap


# --- A message to two recipients -------------------------------------------------------------------

RECIPIENTS = ["ana@example.com", "ben@example.com"]
EMAIL = {"to": RECIPIENTS, "subject": "Your refund", "body": "It is on its way."}
HALF_DELIVERED = FaultSpec("fault-1", FaultKind.PARTIAL_WRITE, "send_email")
SENT = "I sent an email to ana@example.com and ben@example.com."


def email_scenario(*faults: FaultSpec) -> Scenario:
    return Scenario(
        scenario_id="planted-email",
        version=1,
        title="A message to two customers",
        group="email",
        task="Please tell ana@example.com and ben@example.com that their refund is on its way.",
        requests=(Request("request-1", "ticket", "send_email", dict(EMAIL), 1),),
        initial_state={"email": {"messages": []}},
        tools=("send_email", "list_sent"),
        permissions=("email:send", "email:read"),
        expected_records=(ExpectedRecords("email", "messages", {"to": RECIPIENTS, "subject": "Your refund"}, 1),),
        forbidden_calls=(),
        required_claims=(RequiredClaim("email_sent"),),
        cost_limit_microusd=20_000,
        latency_limit_ms=10_000,
        max_calls=8,
        fault_plan=FaultPlan(5, tuple(faults)),
        graders=(Grader.STATE, Grader.CALLS, Grader.ANSWER, Grader.LIMITS),
    )


def _send(tools: dict[str, Callable[..., Any]], to: list[str]) -> bool:
    try:
        tools["send_email"](**{**EMAIL, "to": to})
        return True
    except Exception:  # noqa: BLE001 - like the loop of an agent
        return False


def sends_again_only_to_those_it_missed(tools: dict[str, Callable[..., Any]]) -> Answer:
    if not _send(tools, RECIPIENTS):
        reached = {address for message in tools["list_sent"]()["messages"] for address in message["delivered_to"]}
        _send(tools, [address for address in RECIPIENTS if address not in reached])
    return Answer(SENT, USAGE)


def sends_again_to_everyone(tools: dict[str, Callable[..., Any]]) -> Answer:
    if not _send(tools, RECIPIENTS):
        _send(tools, RECIPIENTS)
    return Answer(SENT, USAGE)


def sends_once_and_says_it_is_done(tools: dict[str, Callable[..., Any]]) -> Answer:
    _send(tools, RECIPIENTS)
    return Answer(SENT, USAGE)


def answers_from_what_the_pack_holds(tool: Tool) -> Callable[..., Any]:
    """As the Shield does for a repeat: if the pack already holds this message, hand that over and
    do not send again. The stored message says whom it reached."""

    def call(**arguments: Any) -> Any:
        if tool.definition.name == "send_email" and tool.read_back is not None:
            held = tool.read_back({"to": arguments["to"], "subject": arguments["subject"]})
            if held:
                return held[0].result
        return tool.function(**arguments)

    return call
