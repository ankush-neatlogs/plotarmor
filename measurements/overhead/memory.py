"""Memory growth for recorded calls, disk size per call and memory of open runs."""

from __future__ import annotations

import multiprocessing as mp
import tempfile
from pathlib import Path
from typing import Any

from plotarmor.runtime import Armor
from plotarmor.runtime.store import SqliteEventStore

from .calls import Target
from .machine import current_rss_bytes, load_average, peak_rss_bytes

MEMORY_COUNTS = (100, 1_000, 10_000)
OPEN_RUNS = 32


def _memory_worker(count: int, queue: Any) -> None:
    try:
        with tempfile.TemporaryDirectory(prefix="plotarmor-memory-") as folder:
            root = Path(folder)
            target = Target()
            events = SqliteEventStore(root / "events.db")
            armor = Armor("agent", "1", events=events)

            @armor.tool(side_effect="read")
            def get_order(order_id: str) -> dict[str, Any]:
                return target.read(order_id)

            rss_before = current_rss_bytes()
            with armor.run():
                for index in range(count):
                    get_order(f"order-{index}")
            rss_after_run = current_rss_bytes()
            peak = peak_rss_bytes()
            events.close()
            disk_bytes = sum(
                path.stat().st_size for path in root.glob("events.db*") if path.is_file()
            )
            rss_after_close = current_rss_bytes()
        queue.put(
            {
                "calls": count,
                "load_average": load_average(),
                "rss_before_bytes": rss_before,
                "peak_rss_bytes": peak,
                "rss_after_run_bytes": rss_after_run,
                "rss_after_close_bytes": rss_after_close,
                "peak_delta_bytes": max(0, peak - rss_before),
                "after_delta_bytes": max(0, rss_after_run - rss_before),
                "disk_bytes": disk_bytes,
                "disk_bytes_per_call": disk_bytes / count,
            }
        )
    except BaseException as exc:  # noqa: BLE001 - the parent must see the failure
        queue.put({"failure": f"{type(exc).__name__}: {exc}"})


def _open_runs_worker(count: int, queue: Any) -> None:
    try:
        with tempfile.TemporaryDirectory(prefix="plotarmor-open-runs-") as folder:
            root = Path(folder)
            target = Target()
            events = SqliteEventStore(root / "events.db")
            armor = Armor("agent", "1", events=events)

            @armor.tool(side_effect="read")
            def get_order(order_id: str) -> dict[str, Any]:
                return target.read(order_id)

            rss_before = current_rss_bytes()
            runs = []
            for _ in range(count):
                run = armor.run()
                run.start()
                runs.append(run)
            rss_open = current_rss_bytes()
            for run in runs:
                run.end()
            rss_closed = current_rss_bytes()
            events.close()
        added = max(0, rss_open - rss_before)
        queue.put(
            {
                "open_runs": count,
                "load_average": load_average(),
                "rss_before_bytes": rss_before,
                "rss_while_open_bytes": rss_open,
                "rss_after_close_bytes": rss_closed,
                "added_bytes": added,
                "bytes_per_open_run": added / count,
            }
        )
    except BaseException as exc:  # noqa: BLE001 - the parent must see the failure
        queue.put({"failure": f"{type(exc).__name__}: {exc}"})


def _child_result(target: Any, argument: int) -> dict[str, Any]:
    context = mp.get_context("spawn")
    queue: Any = context.Queue()
    process = context.Process(target=target, args=(argument, queue))
    process.start()
    result = queue.get(timeout=180)
    process.join(timeout=30)
    if process.is_alive():
        process.terminate()
        process.join(timeout=10)
    queue.close()
    queue.join_thread()
    if "failure" in result:
        raise RuntimeError(f"memory measurement failed: {result['failure']}")
    return result


def measure_memory() -> dict[str, Any]:
    by_calls = {}
    for count in MEMORY_COUNTS:
        by_calls[str(count)] = _child_result(_memory_worker, count)
    open_runs = _child_result(_open_runs_worker, OPEN_RUNS)
    return {
        "load_average": load_average(),
        "recorded_calls": by_calls,
        "open_runs": open_runs,
    }
