"""An Anthropic SDK agent refunds an order twice when an answer is lost.

Run:
    .venv/bin/python examples/anthropic/example.py observe
    .venv/bin/python examples/anthropic/example.py guard

It uses scripted HTTP responses and a local ledger. It makes no network call and uses no key.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx2
from anthropic import Anthropic, AsyncAnthropic, beta_async_tool, beta_tool

from plotarmor.adapters.anthropic import acall, call, record, tool_runner, wrap
from plotarmor.interfaces import FoundEffect
from plotarmor.runtime import Armor

MODEL = "claude-synthetic"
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
            FoundEffect(
                refund["refund_id"],
                dict(refund),
                json.dumps(refund),
            )
            for refund in self.refunds
            if refund["order_id"] == identity["order_id"]
        ]


def make_tool(ledger: Ledger, *, async_: bool = False) -> Any:
    if async_:

        @beta_async_tool
        async def create_refund(order_id: str, amount: int) -> str:
            """Refund one order."""
            return json.dumps(ledger.create_refund(order_id, amount))

        return create_refund

    @beta_tool
    def create_refund(order_id: str, amount: int) -> str:
        """Refund one order."""
        return json.dumps(ledger.create_refund(order_id, amount))

    return create_refund


def _responses() -> list[dict[str, Any]]:
    def tool_use(call_id: str) -> dict[str, Any]:
        return {
            "id": f"msg-{call_id}",
            "type": "message",
            "role": "assistant",
            "model": MODEL,
            "content": [
                {
                    "type": "tool_use",
                    "id": call_id,
                    "name": "create_refund",
                    "input": {"order_id": ORDER, "amount": AMOUNT},
                }
            ],
            "stop_reason": "tool_use",
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 2},
        }

    return [
        tool_use("toolu_1"),
        tool_use("toolu_2"),
        {
            "id": "msg-final",
            "type": "message",
            "role": "assistant",
            "model": MODEL,
            "content": [{"type": "text", "text": f"I refunded {AMOUNT} for {ORDER}."}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 2},
        },
    ]


def make_client(*, async_: bool = False) -> Any:
    responses = iter(_responses())

    def handler(request: Any) -> Any:
        try:
            body = next(responses)
        except StopIteration:
            raise AssertionError("the example made more model requests than it scripted") from None
        return httpx2.Response(200, json=body)

    if async_:

        async def async_handler(request: Any) -> Any:
            return handler(request)

        http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(async_handler))
        return AsyncAnthropic(api_key="synthetic", http_client=http_client)

    http_client = httpx2.Client(transport=httpx2.MockTransport(handler))
    return Anthropic(api_key="synthetic", http_client=http_client)


def _blocks(message: Any) -> list[Any]:
    return list(getattr(message, "content", []))


def _final_text(message: Any) -> str:
    parts = []
    for block in _blocks(message):
        kind = block.get("type") if isinstance(block, Mapping) else getattr(block, "type", None)
        text = block.get("text") if isinstance(block, Mapping) else getattr(block, "text", None)
        if kind == "text" and isinstance(text, str):
            parts.append(text)
    return "\n".join(parts)


def _tool_use_blocks(message: Any) -> list[Any]:
    found = []
    for block in _blocks(message):
        kind = block.get("type") if isinstance(block, Mapping) else getattr(block, "type", None)
        if kind == "tool_use":
            found.append(block)
    return found


def _block_dict(block: Any) -> dict[str, Any]:
    if hasattr(block, "model_dump"):
        return block.model_dump(exclude_none=True)
    if isinstance(block, Mapping):
        return dict(block)
    raise TypeError(f"unsupported content block {type(block).__name__}")


def _tool_message(block: Any) -> tuple[str, str]:
    if isinstance(block, Mapping):
        return str(block.get("id")), str(block.get("name"))
    return str(block.id), str(block.name)


def _run_manual_sync(armor: Armor, client: Any, tool: Any) -> tuple[Any, Any, list[Any]]:
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Please refund order-100."}]
    seen: list[Any] = []
    with armor.run(task_id="ticket-1", requests=[REQUEST], faults=FAULT) as run:
        for _ in range(5):
            message = client.messages.create(
                max_tokens=200, model=MODEL, messages=messages, tools=[tool.to_dict()]
            )
            seen.append(message)
            messages.append({"role": "assistant", "content": [_block_dict(block) for block in _blocks(message)]})
            tool_uses = _tool_use_blocks(message)
            if not tool_uses:
                break
            results = []
            for block in tool_uses:
                call_id, _ = _tool_message(block)
                try:
                    output = call(run, tool, block)
                    results.append({"type": "tool_result", "tool_use_id": call_id, "content": str(output)})
                except Exception as exc:  # noqa: BLE001 - the agent sees the tool error
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call_id,
                            "content": f"{type(exc).__name__}: {exc}",
                            "is_error": True,
                        }
                    )
            messages.append({"role": "user", "content": results})
        record(run, *seen)
    return run, seen[-1], seen


async def _run_manual_async(armor: Armor, client: Any, tool: Any) -> tuple[Any, Any, list[Any]]:
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Please refund order-100."}]
    seen: list[Any] = []
    async with armor.run(task_id="ticket-1", requests=[REQUEST], faults=FAULT) as run:
        for _ in range(5):
            message = await client.messages.create(
                max_tokens=200, model=MODEL, messages=messages, tools=[tool.to_dict()]
            )
            seen.append(message)
            messages.append({"role": "assistant", "content": [_block_dict(block) for block in _blocks(message)]})
            tool_uses = _tool_use_blocks(message)
            if not tool_uses:
                break
            results = []
            for block in tool_uses:
                call_id, _ = _tool_message(block)
                try:
                    output = await acall(run, tool, block)
                    results.append({"type": "tool_result", "tool_use_id": call_id, "content": str(output)})
                except Exception as exc:  # noqa: BLE001 - the agent sees the tool error
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call_id,
                            "content": f"{type(exc).__name__}: {exc}",
                            "is_error": True,
                        }
                    )
            messages.append({"role": "user", "content": results})
        record(run, *seen)
    return run, seen[-1], seen


def _run_runner_sync(armor: Armor, client: Any, tool: Any) -> tuple[Any, Any, list[Any]]:
    with armor.run(task_id="ticket-1", requests=[REQUEST], faults=FAULT) as run:
        runner = tool_runner(
            run,
            client,
            max_tokens=200,
            model=MODEL,
            messages=[{"role": "user", "content": "Please refund order-100."}],
            tools=[tool],
        )
        seen = list(runner)
        record(run, *seen)
    return run, seen[-1], seen


async def _run_runner_async(armor: Armor, client: Any, tool: Any) -> tuple[Any, Any, list[Any]]:
    async with armor.run(task_id="ticket-1", requests=[REQUEST], faults=FAULT) as run:
        runner = tool_runner(
            run,
            client,
            max_tokens=200,
            model=MODEL,
            messages=[{"role": "user", "content": "Please refund order-100."}],
            tools=[tool],
        )
        seen = [message async for message in runner]
        record(run, *seen)
    return run, seen[-1], seen


def run(
    mode: str = "observe",
    *,
    async_: bool = False,
    loop: str = "runner",
    folder: str | Path | None = None,
) -> dict[str, Any]:
    """Run the agent in `mode` ("observe" or "guard") with `loop` ("runner" or "manual")."""
    owned = tempfile.TemporaryDirectory(prefix="plotarmor-anthropic-") if folder is None else None
    try:
        return _run(mode, async_=async_, loop=loop, folder=Path(folder or owned.name))
    finally:
        if owned is not None:
            owned.cleanup()


def _run(mode: str, *, async_: bool, loop: str, folder: Path) -> dict[str, Any]:
    logging.getLogger("anthropic.lib.tools._beta_runner").setLevel(logging.CRITICAL)
    if loop not in ("runner", "manual"):
        raise ValueError("loop must be 'runner' or 'manual'")
    armor = Armor.local("anthropic-support-agent", mode=mode, folder=folder)
    ledger = Ledger()
    tool = wrap(
        armor,
        [make_tool(ledger, async_=async_)],
        declare={
            "create_refund": {
                "side_effect": "irreversible",
                "identity_fields": "order_id",
                "content_fields": "amount",
                # No effect_id_field: read_back reads that field from an object result, not JSON text.
                "timeout_ms": 5_000,
                "read_back": ledger.read_back,
                "not_applicable": NOT_APPLICABLE,
            }
        },
    )[0]
    client = make_client(async_=async_)
    try:
        if loop == "manual":
            if async_:
                run, final_message, _ = asyncio.run(_run_manual_async(armor, client, tool))
            else:
                run, final_message, _ = _run_manual_sync(armor, client, tool)
        else:
            if async_:
                run, final_message, _ = asyncio.run(_run_runner_async(armor, client, tool))
            else:
                run, final_message, _ = _run_runner_sync(armor, client, tool)
        report = armor.check(run, says=SAYS)
        return {
            "mode": mode,
            "loop": loop,
            "refunds": [dict(refund) for refund in ledger.refunds],
            "final": _final_text(final_message),
            "report": report,
            "events": armor.read(run.id),
            "run_id": run.id,
        }
    finally:
        if async_:
            asyncio.run(client.close())
        else:
            client.close()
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
