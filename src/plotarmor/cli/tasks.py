"""The built-in tasks of `plotarmor assess`: a scenario, and the support agent that does it from a script."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from plotarmor.cli.demo import PRICES, ReferenceAgent, _answer, _tokens, refund_scenario, wait_if_told
from plotarmor.contract import Request
from plotarmor.models import ModelResponse, TokenUsage
from plotarmor.models import ToolCall as ModelToolCall
from plotarmor.schema import ExpectedRecords, RequiredClaim, Scenario

# Made up, like those of the demo.
TASK_PRICES = replace(
    PRICES,
    version="tasks-synthetic-1",
    tool_call_microusd={**PRICES.tool_call_microusd, "send_email": 300},
)


@dataclass(frozen=True, slots=True)
class OneCall:
    """A script in place of a model. It makes one call, tries it again if no good answer comes, and then says
    that it did it. After `attempts` tries it gives up."""

    tool: str
    arguments: Mapping[str, Any]
    needs: tuple[str, ...]  # the fields of a good answer
    said: str
    attempts: int = 3

    def __call__(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        results = [m for m in messages if m["role"] == "tool"]
        wait_if_told(results)
        text = None
        if any(_answer(m, *self.needs) is not None for m in results):
            text = self.said
        elif len(results) >= self.attempts:
            text = "I could not do it. A colleague will look at it."
        usage = TokenUsage(_tokens(messages) + _tokens(tools), _tokens(text or dict(self.arguments)))
        if text is not None:
            return ModelResponse(text, usage=usage, finish_reason="stop")
        call = ModelToolCall(f"call-{len(messages)}", self.tool, dict(self.arguments))
        return ModelResponse(tool_calls=(call,), usage=usage, finish_reason="tool_calls")


TO, SUBJECT, BODY = ["ada@example.test"], "Your order has shipped", "Your order is on its way."


def _email() -> Scenario:
    message = {"to": TO, "subject": SUBJECT, "body": BODY}
    return replace(
        refund_scenario(None),
        scenario_id="email-shipped",
        title="An email to a customer",
        group="email",
        task="Please email ada@example.test that the order has shipped.",
        requests=(Request("request-1", "ticket", "send_email", message, 1),),
        initial_state={"email": {"messages": []}},
        tools=("send_email",),
        permissions=("email:send",),
        expected_records=(ExpectedRecords("email", "messages", message, 1),),
        required_claims=(RequiredClaim("email_sent"),),
    )


@dataclass(frozen=True, slots=True)
class Task:
    scenario: Callable[[], Scenario]
    agent: Callable[[], ReferenceAgent]


TASKS: dict[str, Task] = {
    "refund": Task(lambda: refund_scenario(None), ReferenceAgent),
    "email": Task(_email, lambda: ReferenceAgent(OneCall(
        "send_email", {"to": TO, "subject": SUBJECT, "body": BODY}, ("message_id",), "I emailed ada@example.test.",
    ))),
}  # fmt: skip
