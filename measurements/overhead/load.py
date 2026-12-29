"""Many runs at once: threads, asyncio and processes that share one claims file."""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import multiprocessing as mp
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from plotarmor.runtime import Armor
from plotarmor.runtime.store import SqliteEventStore
from plotarmor.shield import SqliteActionStore

from .calls import WRITE_DECLARED, Target
from .checks import verify_writes
from .machine import load_average
from .stats import percentile

LOAD_CONCURRENCIES = (1, 8, 32)
LOAD_CALLS_PER_RUN = 5
PROCESS_COUNT = 4
RUNS_PER_PROCESS = 2


def _latency_summary(latencies: list[float]) -> dict[str, float]:
    if not latencies:
        return {"p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0}
    return {
        "p50_ms": percentile(latencies, 50),
        "p95_ms": percentile(latencies, 95),
        "p99_ms": percentile(latencies, 99),
    }


def _load_result(
    *,
    runs: int,
    requested: int,
    real: int,
    latencies: list[float],
    errors: int,
    lost_events: int,
    elapsed_seconds: float,
    load_start: list[float],
    load_end: list[float],
    label: str,
) -> dict[str, Any]:
    verify_writes(requested, real, label=label)
    return {
        "runs": runs,
        "calls": requested,
        "calls_per_second": requested / elapsed_seconds if elapsed_seconds > 0 else 0.0,
        "wall_seconds": elapsed_seconds,
        "requested_writes": requested,
        "real_writes": real,
        "errors": errors,
        "lost_events": lost_events,
        "load_average": load_start,
        "load_average_end": load_end,
        **_latency_summary(latencies),
    }


def _warmup_load() -> None:
    with tempfile.TemporaryDirectory(prefix="plotarmor-load-warm-") as folder:
        root = Path(folder)
        target = Target()
        events = SqliteEventStore(root / "events.db")
        actions = SqliteActionStore(root / "claims.db", busy_seconds=1.5)
        armor = Armor("agent", "1", events=events, actions=actions, mode="guard")

        @armor.tool(**WRITE_DECLARED)
        def create_refund(order_id: str, amount: int = 50) -> dict[str, Any]:
            return target.write(order_id, amount)

        with armor.run() as run:
            bound = run.bind(create_refund)
            for index in range(LOAD_CALLS_PER_RUN):
                bound(f"warm-{index}")
        events.close()
        actions.close()
        verify_writes(LOAD_CALLS_PER_RUN, target.write_count, label="load warmup")


def measure_threads(concurrency: int, root: Path) -> dict[str, Any]:
    target = Target()
    events = SqliteEventStore(root / f"threads-{concurrency}-events.db")
    actions = SqliteActionStore(root / f"threads-{concurrency}-claims.db", busy_seconds=1.5)
    armor = Armor("agent", "1", events=events, actions=actions, mode="guard")

    @armor.tool(**WRITE_DECLARED)
    def create_refund(order_id: str, amount: int = 50) -> dict[str, Any]:
        return target.write(order_id, amount)

    results: list[tuple[list[float], int, int]] = [([], 0, 0)] * concurrency

    def worker(run_index: int) -> None:
        latencies: list[float] = []
        errors = 0
        lost = 0
        try:
            with armor.run() as run:
                bound = run.bind(create_refund)
                for call_index in range(LOAD_CALLS_PER_RUN):
                    argument = f"thread-{concurrency}-{run_index}-{call_index}"
                    started = time.perf_counter_ns()
                    try:
                        bound(argument)
                    except Exception:  # noqa: BLE001 - counted as an error
                        errors += 1
                    latencies.append((time.perf_counter_ns() - started) / 1e6)
                lost = run.lost_events
        except Exception:  # noqa: BLE001 - counted as an error
            errors += 1
        results[run_index] = (latencies, errors, lost)

    load_start = load_average()
    started = time.perf_counter()
    threads = [threading.Thread(target=worker, args=(index,)) for index in range(concurrency)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    elapsed = time.perf_counter() - started
    load_end = load_average()

    latencies = [value for lat, _, _ in results for value in lat]
    errors = sum(err for _, err, _ in results)
    lost = sum(lost for _, _, lost in results)
    requested = concurrency * LOAD_CALLS_PER_RUN
    real = target.write_count
    events.close()
    actions.close()
    return _load_result(
        runs=concurrency,
        requested=requested,
        real=real,
        latencies=latencies,
        errors=errors,
        lost_events=lost,
        elapsed_seconds=elapsed,
        load_start=load_start,
        load_end=load_end,
        label=f"threads {concurrency}",
    )


def measure_asyncio(concurrency: int, root: Path) -> dict[str, Any]:
    target = Target()
    events = SqliteEventStore(root / f"asyncio-{concurrency}-events.db")
    actions = SqliteActionStore(root / f"asyncio-{concurrency}-claims.db", busy_seconds=1.5)
    armor = Armor("agent", "1", events=events, actions=actions, mode="guard")

    @armor.tool(**WRITE_DECLARED)
    async def create_refund(order_id: str, amount: int = 50) -> dict[str, Any]:
        await asyncio.sleep(0)
        return target.write(order_id, amount)

    async def one_run(run_index: int) -> tuple[list[float], int, int]:
        latencies: list[float] = []
        errors = 0
        lost = 0
        try:
            async with armor.run() as run:
                for call_index in range(LOAD_CALLS_PER_RUN):
                    argument = f"asyncio-{concurrency}-{run_index}-{call_index}"
                    started = time.perf_counter_ns()
                    try:
                        await create_refund(argument)
                    except Exception:  # noqa: BLE001 - counted as an error
                        errors += 1
                    latencies.append((time.perf_counter_ns() - started) / 1e6)
                lost = run.lost_events
        except Exception:  # noqa: BLE001 - counted as an error
            errors += 1
        return latencies, errors, lost

    async def all_runs() -> list[tuple[list[float], int, int]]:
        return list(await asyncio.gather(*(one_run(index) for index in range(concurrency))))

    load_start = load_average()
    started = time.perf_counter()
    results = asyncio.run(all_runs())
    elapsed = time.perf_counter() - started
    load_end = load_average()

    latencies = [value for lat, _, _ in results for value in lat]
    errors = sum(err for _, err, _ in results)
    lost = sum(lost for _, _, lost in results)
    requested = concurrency * LOAD_CALLS_PER_RUN
    real = target.write_count
    events.close()
    actions.close()
    return _load_result(
        runs=concurrency,
        requested=requested,
        real=real,
        latencies=latencies,
        errors=errors,
        lost_events=lost,
        elapsed_seconds=elapsed,
        load_start=load_start,
        load_end=load_end,
        label=f"asyncio {concurrency}",
    )


def _process_worker(
    worker_id: int,
    claims_path: str,
    events_path: str,
    runs: int,
    calls_per_run: int,
    queue: Any,
) -> None:
    try:
        target = Target()
        events = SqliteEventStore(events_path)
        actions = SqliteActionStore(claims_path, busy_seconds=1.5)
        armor = Armor("agent", "1", events=events, actions=actions, mode="guard")

        @armor.tool(**WRITE_DECLARED)
        def create_refund(order_id: str, amount: int = 50) -> dict[str, Any]:
            return target.write(order_id, amount)

        latencies: list[float] = []
        errors = 0
        lost = 0
        for run_index in range(runs):
            try:
                with armor.run() as run:
                    bound = run.bind(create_refund)
                    for call_index in range(calls_per_run):
                        argument = f"process-{worker_id}-{run_index}-{call_index}"
                        started = time.perf_counter_ns()
                        try:
                            bound(argument)
                        except Exception:  # noqa: BLE001 - counted as an error
                            errors += 1
                        latencies.append((time.perf_counter_ns() - started) / 1e6)
                    lost += run.lost_events
            except Exception:  # noqa: BLE001 - counted as an error
                errors += 1
        events.close()
        actions.close()
        queue.put(
            {
                "worker": worker_id,
                "requested": runs * calls_per_run,
                "real": target.write_count,
                "latencies": latencies,
                "errors": errors,
                "lost_events": lost,
                "load_average": load_average(),
            }
        )
    except BaseException as exc:  # noqa: BLE001 - the parent must see the failure
        queue.put({"worker": worker_id, "failure": f"{type(exc).__name__}: {exc}"})


def measure_processes(root: Path) -> dict[str, Any]:
    context = mp.get_context("spawn")
    queue: Any = context.Queue()
    claims_path = root / "processes-claims.db"
    processes = []
    load_start = load_average()
    started = time.perf_counter()
    for worker_id in range(PROCESS_COUNT):
        events_path = root / f"process-{worker_id}-events.db"
        process = context.Process(
            target=_process_worker,
            args=(
                worker_id,
                str(claims_path),
                str(events_path),
                RUNS_PER_PROCESS,
                LOAD_CALLS_PER_RUN,
                queue,
            ),
        )
        process.start()
        processes.append(process)

    results = [queue.get(timeout=120) for _ in range(PROCESS_COUNT)]
    for process in processes:
        process.join(timeout=30)
        if process.is_alive():
            process.terminate()
            process.join(timeout=10)
    elapsed = time.perf_counter() - started
    load_end = load_average()
    queue.close()
    queue.join_thread()

    failures = [result for result in results if "failure" in result]
    if failures:
        raise RuntimeError(f"process load failed: {failures}")
    latencies = [value for result in results for value in result["latencies"]]
    errors = sum(result["errors"] for result in results)
    lost = sum(result["lost_events"] for result in results)
    requested = sum(result["requested"] for result in results)
    real = sum(result["real"] for result in results)
    return _load_result(
        runs=PROCESS_COUNT * RUNS_PER_PROCESS,
        requested=requested,
        real=real,
        latencies=latencies,
        errors=errors,
        lost_events=lost,
        elapsed_seconds=elapsed,
        load_start=load_start,
        load_end=load_end,
        label=f"{PROCESS_COUNT} processes",
    )


class _CountingEvents:
    def __init__(self, inner: SqliteEventStore) -> None:
        self._inner = inner
        self.count = 0
        self.latencies_ms: list[float] = []

    def append(self, event: Any) -> None:
        started = time.perf_counter_ns()
        self._inner.append(event)
        self.latencies_ms.append((time.perf_counter_ns() - started) / 1e6)
        self.count += 1

    def read(self, *args: Any) -> Any:
        return self._inner.read(*args)

    def close(self) -> None:
        self._inner.close()


def measure_store_throughput(samples: int = 80) -> dict[str, Any]:
    """Measure event and guarded-write throughput in the local SQLite store."""
    with tempfile.TemporaryDirectory(prefix="plotarmor-store-overhead-") as folder:
        root = Path(folder)
        target = Target()
        raw_events = SqliteEventStore(root / "events.db")
        events = _CountingEvents(raw_events)
        actions = SqliteActionStore(root / "claims.db", busy_seconds=1.5)
        armor = Armor("agent", "1", events=events, actions=actions, mode="guard")

        @armor.tool(**WRITE_DECLARED)
        def create_refund(order_id: str, amount: int = 50) -> dict[str, Any]:
            return target.write(order_id, amount)

        latencies: list[float] = []
        started = time.perf_counter()
        try:
            with armor.run(task_id="throughput"):
                for index in range(samples):
                    call_started = time.perf_counter_ns()
                    create_refund(f"throughput-{index}")
                    latencies.append((time.perf_counter_ns() - call_started) / 1e6)
        finally:
            events.close()
            actions.close()
        elapsed = time.perf_counter() - started
        verify_writes(samples, target.write_count, label="store throughput")
    return {
        "backend": "sqlite",
        "calls": samples,
        "events": events.count,
        "guarded_writes": target.write_count,
        "events_per_second": events.count / elapsed,
        "guarded_writes_per_second": target.write_count / elapsed,
        "event_append_p50_ms": percentile(events.latencies_ms, 50),
        "event_append_p95_ms": percentile(events.latencies_ms, 95),
        "event_disk_wait": (
            "SQLite WAL synchronous=NORMAL does not force a full disk flush for every event."
        ),
        "wall_seconds": elapsed,
        "p50_ms": percentile(latencies, 50),
        "p95_ms": percentile(latencies, 95),
        "load_average": load_average(),
        "postgres": {"status": "not_assessed", "reason": "PLOTARMOR_TEST_POSTGRES is not set."},
    }


def _show_http(server: Any, path: str) -> float:
    port = server.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    started = time.perf_counter_ns()
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        if response.status != 200:
            raise RuntimeError(f"plotarmor show returned HTTP {response.status} for {path}")
    finally:
        connection.close()
    return (time.perf_counter_ns() - started) / 1e6


def _show_directory(count: int, root: Path) -> tuple[Path, str]:
    base = root / f"base-{count}"
    command = [sys.executable, "-m", "plotarmor", "demo", "--json", "--dir", str(base)]
    done = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"plotarmor demo failed: {done.stderr[-500:]}")
    passports = sorted((base / "records" / "Passport").glob("*.json"))
    results = sorted((base / "records" / "RunResult").glob("*.json"))
    if not passports or not results:
        raise RuntimeError("plotarmor demo made no run records")
    passport = json.loads(passports[0].read_text(encoding="utf-8"))
    run_result = json.loads(results[0].read_text(encoding="utf-8"))
    run_id = passport["run_id"]
    result_by_run = next((json.loads(path.read_text(encoding="utf-8")) for path in results if json.loads(path.read_text(encoding="utf-8"))["run_id"] == run_id), run_result)
    directory = root / f"show-{count}"
    passport_dir = directory / "records" / "Passport"
    result_dir = directory / "records" / "RunResult"
    passport_dir.mkdir(parents=True)
    result_dir.mkdir(parents=True)
    for index in range(count):
        current = run_id if index == 0 else f"synthetic-{count}-{index}"
        passport_item = json.loads(json.dumps(passport))
        result_item = json.loads(json.dumps(result_by_run))
        passport_item["run_id"] = current
        result_item["run_id"] = current
        passport_path = passport_dir / f"{hashlib.sha256(current.encode()).hexdigest()[:40]}.json"
        result_path = result_dir / f"{hashlib.sha256(current.encode()).hexdigest()[:40]}.json"
        passport_path.write_text(json.dumps(passport_item), encoding="utf-8")
        result_path.write_text(json.dumps(result_item), encoding="utf-8")
    return directory, run_id


def measure_show_queries(counts: tuple[int, ...] = (10, 1_000, 10_000)) -> dict[str, Any]:
    """Measure list and report HTTP addresses served by `plotarmor show`."""
    from plotarmor.cli.show import create_server

    result: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="plotarmor-show-overhead-") as folder:
        root = Path(folder)
        for count in counts:
            directory, assessment_id = _show_directory(count, root)
            server = create_server(directory, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                list_times = [_show_http(server, "/v1/passports?limit=200") for _ in range(3)]
                report_times = [_show_http(server, f"/v1/runs/{assessment_id}/result") for _ in range(3)]
            finally:
                server.shutdown()
                thread.join(timeout=10)
                server.server_close()
            result[str(count)] = {
                "runs": count,
                "list": {
                    "address": "/v1/passports",
                    "calls": len(list_times),
                    "p50_ms": percentile(list_times, 50),
                    "p95_ms": percentile(list_times, 95),
                },
                "report": {
                    "address": f"/v1/runs/{assessment_id}/result",
                    "calls": len(report_times),
                    "p50_ms": percentile(report_times, 50),
                    "p95_ms": percentile(report_times, 95),
                },
            }
    return result


def measure_load() -> dict[str, Any]:
    out: dict[str, Any] = {"threads": {}, "asyncio": {}, "processes": {}}
    with tempfile.TemporaryDirectory(prefix="plotarmor-load-") as folder:
        root = Path(folder)
        _warmup_load()
        for concurrency in LOAD_CONCURRENCIES:
            out["threads"][str(concurrency)] = measure_threads(concurrency, root)
        for concurrency in LOAD_CONCURRENCIES:
            out["asyncio"][str(concurrency)] = measure_asyncio(concurrency, root)
        out["processes"][f"{PROCESS_COUNT}_processes_{PROCESS_COUNT * RUNS_PER_PROCESS}_runs"] = (
            measure_processes(root)
        )
    out["load_average"] = load_average()
    return out
