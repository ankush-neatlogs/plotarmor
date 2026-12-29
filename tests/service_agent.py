"""One process of an agent that refunds an order in guard mode, with the service as its memory.

    python -m tests.service_agent '{"url": "http://127.0.0.1:1234", "folder": "/tmp/x", "name": "a"}'

The key comes in the environment, as PLOTARMOR_KEY. The target system is a file in `folder` with one
line for each refund, which all agents share. Every answer of the tool gets lost: it makes the refund
and then times out, and the agent tries again until it has an answer. With `hold`, the tool waits after
its write until the file `go` is there, so that a test can do something at that moment. The last line of
the output is what the agent got, and what each of its tries ended with.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from plotarmor.client import Client, HttpActionStore
from plotarmor.interfaces import FoundEffect, ToolTimeout, WriteRefused
from plotarmor.runtime import Armor, SqliteEventStore

PATIENCE = 90.0  # seconds that the agent goes on trying. Far more than any step takes


def main(url: str, folder: str, name: str, start_at: float = 0.0, hold: bool = False) -> dict[str, Any]:
    ledger, go = Path(folder, "ledger.jsonl"), Path(folder, "go")
    client = Client(url, os.environ["PLOTARMOR_KEY"])
    armor = Armor(
        "refund-agent",
        "1",
        mode="guard",
        organization=client.org_id,
        project=client.project_id,
        events=SqliteEventStore(Path(folder, f"events-{name}.db")),
        actions=HttpActionStore(client),
    )

    def create_refund(order_id: str, amount: int) -> dict[str, Any]:
        refund = {"refund_id": f"refund-{name}-{time.monotonic_ns()}", "order_id": order_id, "amount": amount}
        file = os.open(ledger, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.write(file, json.dumps(refund).encode() + b"\n")
        os.close(file)
        waited = time.monotonic()
        while hold and not go.exists() and time.monotonic() - waited < PATIENCE:
            time.sleep(0.02)
        raise ToolTimeout("the refund was made, and its answer was lost")

    def read_back(identity: Any) -> list[FoundEffect]:
        lines = ledger.read_text().splitlines() if ledger.exists() else []
        found = [json.loads(line) for line in lines]
        return [FoundEffect(r["refund_id"], r, r) for r in found if r["order_id"] == identity["order_id"]]

    refund = armor.tool(
        create_refund,
        side_effect="irreversible",
        identity_fields="order_id",
        content_fields="amount",
        effect_id_field="refund_id",
        timeout_ms=1_000,
        settle_ms=200,
        read_back=read_back,
    )
    time.sleep(max(0.0, start_at - time.time()))
    answer, tries, deadline = None, [], time.monotonic() + PATIENCE
    with armor.run(task_id="ticket-1"):
        while answer is None and time.monotonic() < deadline:
            try:
                answer = refund(order_id="order-1", amount=50)
            except ToolTimeout:
                tries.append("timeout")
            except WriteRefused as refusal:
                tries.append(refusal.code)
                if refusal.code != "shield_failed":  # the service is down. Anything else is final
                    break
                time.sleep(0.2)
    return {"answer": answer, "tries": tries}


if __name__ == "__main__":
    print(json.dumps(main(**json.loads(sys.argv[1]))))
