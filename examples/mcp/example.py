"""One refund is asked for, and its answer gets lost. The client calls again, as every client may.

    python examples/mcp/example.py            without PlotArmor, and then with it

The client and the server are the same both times. Only the command that starts the server differs.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent


def call(command: list[str], name: str, arguments: dict) -> dict | None:
    """Start the server, make one call, and return its result, or None if the server ended first."""
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert process.stdin and process.stdout
    hello = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "example", "version": "1"}}
    result = None
    for id, method, params in ((1, "initialize", hello), (2, "tools/call", {"name": name, "arguments": arguments})):
        process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": id, "method": method, "params": params}).encode() + b"\n")
        process.stdin.flush()
        line = process.stdout.readline()
        result = json.loads(line)["result"] if line else None
    process.stdin.close()
    process.wait()
    process.stdout.close()
    return result


def refund(command: list[str]) -> None:
    for attempt in (1, 2):
        result = call(command, "create_refund", {"order_id": "order-1", "amount": 50})
        if result is None or result.get("isError"):
            print(f"  call {attempt}: no answer")
        else:
            print(f"  call {attempt}: {result['structuredContent']['refund_id']}")


with tempfile.TemporaryDirectory() as folder:
    ledger = Path(folder, "ledger.jsonl")
    config = Path(folder, "plotarmor-mcp.json")
    config.write_text((HERE / "plotarmor-mcp.json").read_text())  # the records go beside it
    server = [sys.executable, str(HERE / "server.py"), str(ledger)]
    proxy = [sys.executable, "-m", "plotarmor.adapters.mcp", "--config", str(config), "--task-id", "ticket-1", "--"]
    for title, command in (("without PlotArmor", server), ("with PlotArmor", [*proxy, *server])):
        ledger.unlink(missing_ok=True)
        print(title)
        refund(command)
        print(f"  refunds made: {len(ledger.read_text().splitlines())}")
