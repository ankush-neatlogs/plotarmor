"""A fake MCP server for refunds. It dies after the first refund, before it answers.

    python server.py LEDGER

The refunds are lines in the file LEDGER. All data is synthetic, and nothing uses the network.
"""

import json
import sys
from pathlib import Path

ledger = Path(sys.argv[1])
order = {"order_id": {"type": "string"}}
TOOLS = [
    {"name": "create_refund", "inputSchema": {"type": "object", "properties": {**order, "amount": {"type": "integer"}}}},
    {"name": "list_refunds", "inputSchema": {"type": "object", "properties": order}},
]


def refunds() -> list:
    return [json.loads(line) for line in ledger.read_text().splitlines()] if ledger.exists() else []


def call(name: str, arguments: dict) -> dict:
    if name == "list_refunds":
        return {"refunds": [made for made in refunds() if made["order_id"] == arguments["order_id"]]}
    made = {"refund_id": f"re_{len(refunds()) + 1}", **arguments}
    with ledger.open("a") as file:
        file.write(json.dumps(made) + "\n")
    if len(refunds()) == 1:
        sys.exit("The server dies now. The refund is made, and nobody was told.")
    return made


for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    params = message.get("params", {})
    if message["method"] == "initialize":
        info = {"name": "refunds", "version": "1"}
        result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": info}
    elif message["method"] == "tools/list":
        result = {"tools": TOOLS}
    elif message["method"] == "tools/call":
        value = call(params["name"], params["arguments"])
        result = {"content": [{"type": "text", "text": json.dumps(value)}], "structuredContent": value}
    else:
        error = {"code": -32601, "message": f"no method {message['method']}"}
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": error}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
