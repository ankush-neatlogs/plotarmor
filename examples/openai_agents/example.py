"""An OpenAI Agents SDK agent refunds an order twice when an answer is lost.

Run:
    .venv/bin/python examples/openai_agents/example.py observe
    .venv/bin/python examples/openai_agents/example.py guard

It uses a scripted model and a local ledger. It makes no network call and uses no key.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path
from typing import Any

from agents import Agent, Runner, function_tool, set_tracing_disabled
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
from agents.usage import Usage

from plotarmor.adapters.openai_agents import record, wrap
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


def make_tool(ledger: Ledger, *, async_: bool = False) -> Any:
    if async_:

        @function_tool
        async def create_refund(order_id: str, amount: int) -> dict[str, Any]:
            """Refund one order."""
            return ledger.create_refund(order_id, amount)

        return create_refund

    @function_tool
    def create_refund(order_id: str, amount: int) -> dict[str, Any]:
        """Refund one order."""
        return ledger.create_refund(order_id, amount)

    return create_refund


def scripted_model() -> ScriptedModel:
    def step(output: list[Any]) -> ModelStep:
        return ModelStep(
            output=output,
            usage=Usage(input_tokens=10, output_tokens=2, total_tokens=12),
        )

    arguments = {"order_id": ORDER, "amount": AMOUNT}
    return ScriptedModel(
        [
            step([function_call("create_refund", arguments, call_id="call-1")]),
            step([function_call("create_refund", arguments, call_id="call-2")]),
            step([assistant_message(f"I refunded {AMOUNT} for {ORDER}.")]),
        ]
    )


def run(mode: str = "observe", *, async_: bool = False, folder: str | Path | None = None) -> dict[str, Any]:
    """Run the agent in `mode` ("observe" or "guard") and return the ledger and the verdict."""
    owned = tempfile.TemporaryDirectory(prefix="plotarmor-openai-agents-") if folder is None else None
    try:
        return _run(mode, async_=async_, folder=Path(folder or owned.name))
    finally:
        if owned is not None:
            owned.cleanup()


def _run(mode: str, *, async_: bool, folder: Path) -> dict[str, Any]:
    set_tracing_disabled(True)
    armor = Armor.local("openai-agents-support-agent", mode=mode, folder=folder)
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
    agent = Agent(name="support", model=scripted_model(), tools=tool)
    message = "Please refund order-100."
    try:
        if async_:

            async def runner() -> tuple[Any, Any]:
                async with armor.run(task_id="ticket-1", requests=[REQUEST], faults=FAULT) as run:
                    result = await Runner.run(agent, message)
                    record(run, result, model="scripted")
                return run, result

            run, result = asyncio.run(runner())
        else:
            with armor.run(task_id="ticket-1", requests=[REQUEST], faults=FAULT) as run:
                result = Runner.run_sync(agent, message)
                record(run, result, model="scripted")
        report = armor.check(run, says=SAYS)
        items = result.to_input_list()
        outputs = [
            {"call_id": item.get("call_id"), "output": item.get("output")}
            for item in items
            if item.get("type") == "function_call_output"
        ]
        return {
            "mode": mode,
            "refunds": [dict(refund) for refund in ledger.refunds],
            "final": result.final_output,
            "outputs": outputs,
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
