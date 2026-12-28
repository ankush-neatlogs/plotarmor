"""What a wrapped call costs. Run it with `.venv/bin/python -m tests.measure_runtime_overhead`.

It is not a test: a busy machine would make it fail. docs/wrapping-tools.md states the results.
"""

from __future__ import annotations

import tempfile
import time
from typing import Any

from plotarmor.runtime import Armor, SqliteEventStore

CALLS = 5_000


class NoEvents:
    def append(self, event: Any) -> None: ...

    def read(self, *_: Any) -> list[Any]:
        return []


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        for name, store in (
            ("no storage", NoEvents()),
            ("SQLite", SqliteEventStore(f"{directory}/normal.db")),
            ("SQLite, synchronous=FULL", SqliteEventStore(f"{directory}/full.db", synchronous="FULL")),
        ):
            armor = Armor("agent", "1", events=store)

            @armor.tool
            def get_order(order_id: str, page: int = 1) -> dict[str, Any]:
                return {"order_id": order_id, "page": page, "items": [1, 2, 3]}

            times = []
            with armor.run():
                for _ in range(CALLS):
                    started = time.perf_counter_ns()
                    get_order("order-1", page=2)
                    times.append((time.perf_counter_ns() - started) / 1e6)
            times.sort()
            print(f"{name}: p50 {times[CALLS // 2]:.2f} ms, p95 {times[CALLS * 95 // 100]:.2f} ms")
            if isinstance(store, SqliteEventStore):
                store.close()


if __name__ == "__main__":
    main()
