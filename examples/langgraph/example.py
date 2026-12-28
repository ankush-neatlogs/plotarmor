"""A LangGraph agent refunds an order twice when an answer is lost.

Run:
    .venv/bin/python examples/langgraph/example.py observe
    .venv/bin/python examples/langgraph/example.py guard

It uses a scripted chat model and a local ledger. It makes no network call and uses no key.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path
from typing import Annotated, Any, TypedDict

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.graph import START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition

from plotarmor.adapters.langgraph import record, wrap
from plotarmor.interfaces import FoundEffect
from plotarmor.runtime import Armor

ORDER = "order-100"
AMOUNT = 50
REQUEST = {"tool": "create_refund", "fields": {"order_id": ORDER, "amount": AMOUNT}}
FAULT = {"create_refund": "timeout_after_effect"}
SAYS = {"create_refund": "I refunded {amount} for {order_id}."}
NOT_APPLICABLE = dict.fromkeys(("auth", "pagination", "rate_limits"), "A local ledger.")


class Ledger:
    """The fake payment system. `refunds` is what really happened."""

    def __init__(self) -> None:
        self.refunds: list[dict[str, Any]] = []

    def create_refund(self, order_id: str, amount: int) -> dict[str, Any]:
        refund = {
            "refund_id": f"refund-{len(self.refunds) + 1}",
            "order_id": order_id,
            "amount": amount,
        }
        self.refunds.append(refund)
        return dict(refund)

    def read_back(self, identity: dict[str, Any]) -> list[FoundEffect]:
        return [
            FoundEffect(refund["refund_id"], dict(refund), dict(refund))
            for refund in self.refunds
            if refund["order_id"] == identity["order_id"]
        ]


class State(TypedDict):
    messages: Annotated[list[Any], add_messages]


class ScriptedChatModel(BaseChatModel):
    """A fake LangChain chat model. It returns the scripted messages in order."""

    responses: list[AIMessage]
    index: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, *, tool_choice: str | None = None, **kwargs: Any) -> Any:
        return self

    def _generate(
        self,
        messages: Any,
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        response = self.responses[self.index]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=response)])

    async def _agenerate(
        self,
        messages: Any,
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._generate(messages, stop, run_manager, **kwargs)


def make_tool(ledger: Ledger, *, async_: bool = False) -> Any:
    if async_:

        @tool
        async def create_refund(order_id: str, amount: int) -> dict[str, Any]:
            """Refund one order."""
            return ledger.create_refund(order_id, amount)

        return create_refund

    @tool
    def create_refund(order_id: str, amount: int) -> dict[str, Any]:
        """Refund one order."""
        return ledger.create_refund(order_id, amount)

    return create_refund


def scripted_model() -> ScriptedChatModel:
    call = {"name": "create_refund", "args": {"order_id": ORDER, "amount": AMOUNT}, "type": "tool_call"}
    usage = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}
    return ScriptedChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{**call, "id": "call-1"}],
                usage_metadata=usage,
                response_metadata={"model_name": "scripted"},
            ),
            AIMessage(
                content="",
                tool_calls=[{**call, "id": "call-2"}],
                usage_metadata=usage,
                response_metadata={"model_name": "scripted"},
            ),
            AIMessage(
                content=f"I refunded {AMOUNT} for {ORDER}.",
                usage_metadata=usage,
                response_metadata={"model_name": "scripted"},
            ),
        ]
    )


def build_graph(model: Any, tools: list[Any], *, async_: bool = False) -> Any:
    graph = StateGraph(State)
    node = ToolNode(tools, handle_tool_errors=True)
    if async_:

        async def chat(state: State) -> dict[str, Any]:
            return {"messages": [await model.ainvoke(state["messages"])]}

        graph.add_node("chat", chat)
    else:

        def chat(state: State) -> dict[str, Any]:
            return {"messages": [model.invoke(state["messages"])]}

        graph.add_node("chat", chat)
    graph.add_node("tools", node)
    graph.add_edge(START, "chat")
    graph.add_conditional_edges("chat", tools_condition)
    graph.add_edge("tools", "chat")
    return graph.compile()


def run(mode: str = "observe", *, async_: bool = False, folder: str | Path | None = None) -> dict[str, Any]:
    """Run the agent in `mode` ("observe" or "guard") and return the ledger and the verdict."""
    owned = tempfile.TemporaryDirectory(prefix="plotarmor-langgraph-") if folder is None else None
    try:
        return _run(mode, async_=async_, folder=Path(folder or owned.name))
    finally:
        if owned is not None:
            owned.cleanup()


def _run(mode: str, *, async_: bool, folder: Path) -> dict[str, Any]:
    armor = Armor.local("langgraph-support-agent", mode=mode, folder=folder)
    ledger = Ledger()
    tool = wrap(
        armor,
        [make_tool(ledger, async_=async_)],
        declare={
            "create_refund": {
                "side_effect": "irreversible",
                "identity_fields": "order_id",
                "content_fields": "amount",
                "effect_id_field": "refund_id",
                "timeout_ms": 5_000,
                "read_back": ledger.read_back,
                "not_applicable": NOT_APPLICABLE,
            }
        },
    )
    graph = build_graph(scripted_model(), tool, async_=async_)
    message = [HumanMessage(content="Please refund order-100.")]
    try:
        if async_:

            async def agent() -> tuple[Any, dict[str, Any]]:
                async with armor.run(task_id="ticket-1", requests=[REQUEST], faults=FAULT) as run:
                    state = await graph.ainvoke({"messages": message})
                    record(run, state)
                return run, state

            run, state = asyncio.run(agent())
        else:
            with armor.run(task_id="ticket-1", requests=[REQUEST], faults=FAULT) as run:
                state = graph.invoke({"messages": message})
                record(run, state)
        report = armor.check(run, says=SAYS)
        messages = list(state["messages"])
        final = next(message.content for message in reversed(messages) if isinstance(message, AIMessage))
        return {
            "mode": mode,
            "refunds": [dict(refund) for refund in ledger.refunds],
            "final": final,
            "messages": messages,
            "report": report,
            "events": armor.read(run.id),
            "run_id": run.id,
        }
    finally:
        armor.events.close()


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "observe"
    if mode not in ("observe", "guard"):
        print("usage: example.py [observe|guard]", file=sys.stderr)
        return 2
    result = run(mode)
    print(f"refunds: {len(result['refunds'])}")
    print(f"verdict: {result['report'].verdict}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
