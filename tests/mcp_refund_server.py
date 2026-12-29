"""A fake MCP server that refunds, for the tests of the proxy. It needs nothing but Python.

    python mcp_refund_server.py FOLDER [exit|silent|slow]

The refunds are lines in FOLDER/ledger.jsonl, so they outlive the process as in a real payment system. The
word says how the answer to the first refund gets lost, after it was made: the server dies, never answers,
or answers only after a second. FOLDER/received.log holds every line as it arrived.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

FOLDER = Path(sys.argv[1])
LOSE = sys.argv[2] if len(sys.argv) > 2 else ""
LEDGER = FOLDER / "ledger.jsonl"

REFUND = {"order_id": {"type": "string"}, "amount": {"type": "integer"}, "note": {"type": "string"}}
TOOLS = [
    {"name": "create_refund", "description": "Refund.", "inputSchema": {"type": "object", "properties": REFUND},
     "annotations": {"idempotentHint": True}},
    {"name": "list_refunds", "inputSchema": {"type": "object", "properties": {"order_id": {"type": "string"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "shop.pay", "inputSchema": {"type": "object", "properties": REFUND},
     "annotations": {"readOnlyHint": True, "idempotentHint": True}},
    {"name": "confirm_refund", "inputSchema": {"type": "object", "properties": REFUND}},
]  # fmt: skip


def refunds() -> list[dict[str, Any]]:
    return [json.loads(line) for line in LEDGER.read_text().splitlines()] if LEDGER.exists() else []


def refund(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    made = {"refund_id": f"re_{len(refunds()) + 1}", "tool": tool, **arguments}
    with LEDGER.open("a") as ledger:
        ledger.write(json.dumps(made) + "\n")
    return made


def call(name: str, params: dict[str, Any]) -> dict[str, Any] | None:
    arguments = params.get("arguments", {})
    if name == "list_refunds":
        found = [item for item in refunds() if item["order_id"] == arguments["order_id"]]
        page = {"refunds": found, "next_cursor": "2"} if (FOLDER / "paged").exists() else {"refunds": found}
        return {"content": [{"type": "text", "text": json.dumps(page)}]}
    if name == "confirm_refund" and "inputResponses" not in params:
        return {"resultType": "input_required", "requestState": "opaque", "inputRequests": {}}
    if name not in {tool["name"] for tool in TOOLS}:
        return None
    if arguments.get("amount", 1) <= 0:
        return {"content": [{"type": "text", "text": "the amount must be positive"}], "isError": True}
    first = not refunds()
    made = refund(name, arguments)
    if first and LOSE == "exit":
        sys.exit(3)
    if first and LOSE == "silent":
        return {}
    if first and LOSE == "slow":
        time.sleep(1)
    text = f"Refunded {made['amount']} for {made['order_id']}."
    return {"resultType": "complete", "content": [{"type": "text", "text": text}], "structuredContent": made}


def answer(message: dict[str, Any]) -> dict[str, Any] | None:
    method, params = message["method"], message.get("params", {})
    if method == "initialize":
        info = {"name": "refunds", "version": "1"}
        return {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": info}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return call(params["name"], params)
    return None


def main() -> None:
    for line in sys.stdin.buffer:
        with (FOLDER / "received.log").open("ab") as log:
            log.write(line)
        message = json.loads(line)
        if "id" not in message or "method" not in message:
            continue
        result = answer(message)
        if result == {}:
            continue
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        if result is None:
            reply["error"] = {"code": -32601, "message": f"no {message['method']}"}
        else:
            reply["result"] = result
        # Not the form that json.dumps has by default, so that a proxy that writes it anew is noticed.
        sys.stdout.write(json.dumps(reply, separators=(" , ", " :  ")) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
