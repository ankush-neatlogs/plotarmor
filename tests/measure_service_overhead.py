"""What a guarded write costs when the service is the memory of the Shield.

    .venv/bin/python -m tests.measure_service_overhead

It is not a test: a busy machine would make it fail. docs/service.md states the results. It starts
Postgres as the tests do, and the service as a process of its own, on this machine. The tool returns at
once and has no read-back, so the time is that of PlotArmor: one claim before the write and one finish
after it, each a call to the service and a transaction that Postgres flushes to its disk, and the events
in a local SQLite file that are sent in the background.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any

from plotarmor.client import Client, EventSender, HttpActionStore
from plotarmor.runtime import Armor, SqliteEventStore
from plotarmor.storage import Database, create_key
from tests.postgres_support import PostgresCase
from tests.service_support import ServiceProcess

CALLS = 500
BUDGET_MS = 40  # docs/architecture.md, section 10: a guarded write with the service in the same region


def measure(armor: Armor) -> list[float]:
    def create_refund(order_id: str, amount: int) -> dict[str, Any]:
        return {"refund_id": f"refund-{order_id}", "order_id": order_id, "amount": amount}

    refund = armor.tool(
        create_refund, side_effect="irreversible", identity_fields="order_id", content_fields="amount",
        effect_id_field="refund_id", timeout_ms=1_000,
    )  # fmt: skip
    times = []
    with armor.run(task_id=f"ticket-{time.time_ns()}"):
        for number in range(CALLS + 20):
            started = time.perf_counter_ns()
            refund(order_id=f"order-{number}", amount=50)
            times.append((time.perf_counter_ns() - started) / 1e6)
    return sorted(times[20:])  # the first calls open the connections


def report(name: str, times: list[float]) -> None:
    p50, p95, worst = times[len(times) // 2], times[len(times) * 95 // 100], times[-1]
    print(f"{name}: p50 {p50:.1f} ms, p95 {p95:.1f} ms, longest {worst:.1f} ms")


def main() -> None:
    PostgresCase.setUpClass()
    service = ServiceProcess(PostgresCase.service_url)
    try:
        database = Database(PostgresCase.service_url, connections=1)
        key = create_key(database, "org-1", "project-1", ["ingest"])[0]
        database.close()
        client = Client(service.start(), key)
        with tempfile.TemporaryDirectory() as folder:
            local = Armor(
                "agent", "1", mode="guard", events=SqliteEventStore(Path(folder, "local.db")),
                actions=Path(folder, "claims.db"),
            )  # fmt: skip
            report("a guarded write with a local SQLite store", measure(local))
            sender = EventSender(SqliteEventStore(Path(folder, "sent.db")), client)
            shared = Armor(
                "agent", "1", mode="guard", organization=client.org_id, project=client.project_id,
                events=sender, actions=HttpActionStore(client),
            )  # fmt: skip
            times = measure(shared)
            report("a guarded write with the service on this machine", times)
            print(
                f"the budget is {BUDGET_MS} ms at p95: {'kept' if times[len(times) * 95 // 100] <= BUDGET_MS else 'MISSED'}"
            )
            print(f"all events arrived at the service: {sender.close(30) and sender.lost == 0}")
            client.close()
    finally:
        service.kill()
        PostgresCase.doClassCleanups()


if __name__ == "__main__":
    main()
