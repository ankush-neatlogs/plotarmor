"""Per-call and per-run overhead of PlotArmor against the same plain function."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from plotarmor.runtime import Armor
from plotarmor.runtime.store import SqliteEventStore
from plotarmor.shield import SqliteActionStore

from .checks import verify_writes
from .machine import load_average
from .stats import percentile, summarize

PER_CALL_SAMPLES = 800
PER_CALL_BLOCK = 20
PER_CALL_WARMUP = 50
PER_RUN_PAIRS = 60
PER_RUN_BLOCK = 6
PER_RUN_WARMUP = 3
READS_PER_RUN = 10

WRITE_DECLARED: dict[str, Any] = {
    "side_effect": "write",
    "identity_fields": "order_id",
    "content_fields": "amount",
    "effect_id_field": "refund_id",
    "timeout_ms": 30_000,
}


class Target:
    """A small synthetic target system with an exact count of real writes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: dict[str, list[dict[str, Any]]] = {}
        self.write_count = 0

    def read(self, order_id: str, page: int = 1) -> dict[str, Any]:
        return {"order_id": order_id, "page": page, "items": [1, 2, 3]}

    def write(self, order_id: str, amount: int = 50) -> dict[str, Any]:
        with self._lock:
            self.write_count += 1
            record = {
                "refund_id": f"refund-{self.write_count}",
                "order_id": order_id,
                "amount": amount,
            }
            self._records.setdefault(order_id, []).append(record)
        return record

    def read_back(self, identity: dict[str, Any]) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._records.get(identity["order_id"], ()))


def _timed_ns(function: Callable[[Any], Any], argument: Any) -> int:
    started = time.perf_counter_ns()
    function(argument)
    return time.perf_counter_ns() - started


def _measure_pairs(
    armored: Callable[[str], Any],
    base: Callable[[str], Any],
    arguments: list[str],
    warmup_arguments: list[str],
    *,
    block_size: int,
    read_back: Callable[[dict[str, Any]], Any] | None = None,
    seed: int = 1,
) -> dict[str, Any]:
    for argument in warmup_arguments:
        armored(argument)
        base(argument)
        if read_back is not None:
            read_back({"order_id": argument})

    added_ms: list[float] = []
    baseline_ms: list[float] = []
    wrapped_ms: list[float] = []
    read_back_ms: list[float] = []
    added_without_read_back_ms: list[float] = []
    for index, argument in enumerate(arguments):
        if index % 2 == 0:
            base_ns = _timed_ns(base, argument)
            armor_ns = _timed_ns(armored, argument)
        else:
            armor_ns = _timed_ns(armored, argument)
            base_ns = _timed_ns(base, argument)
        added_ms.append((armor_ns - base_ns) / 1e6)
        baseline_ms.append(base_ns / 1e6)
        wrapped_ms.append(armor_ns / 1e6)
        if read_back is not None:
            rb_ns = _timed_ns(read_back, {"order_id": argument})
            read_back_ms.append(rb_ns / 1e6)
            added_without_read_back_ms.append((armor_ns - base_ns - rb_ns) / 1e6)

    result: dict[str, Any] = {
        "load_average": load_average(),
        "block_size": block_size,
        "added": summarize(added_ms, block_size, seed=seed),
        "baseline": {
            "p50_ms": percentile(baseline_ms, 50),
            "p95_ms": percentile(baseline_ms, 95),
            "p99_ms": percentile(baseline_ms, 99),
        },
        "wrapped": {
            "p50_ms": percentile(wrapped_ms, 50),
            "p95_ms": percentile(wrapped_ms, 95),
            "p99_ms": percentile(wrapped_ms, 99),
        },
    }
    if read_back is not None:
        result["read_back_alone"] = summarize(read_back_ms, block_size, seed=seed + 10)
        result["added_without_read_back"] = summarize(
            added_without_read_back_ms, block_size, seed=seed + 20
        )
    return result


def _write_armor(
    root: Path,
    name: str,
    target: Target,
    *,
    mode: str = "observe",
    claims: bool = False,
    with_read_back: bool = False,
) -> tuple[Armor, SqliteEventStore, SqliteActionStore | None, Callable[[str], Any]]:
    events = SqliteEventStore(root / f"{name}-events.db")
    actions = (
        SqliteActionStore(root / f"{name}-claims.db", busy_seconds=1.5) if claims else None
    )
    armor = Armor("agent", "1", events=events, actions=actions, mode=mode)
    declared = dict(WRITE_DECLARED)
    if with_read_back:
        declared["read_back"] = target.read_back
        declared["settle_ms"] = 0

    @armor.tool(**declared)
    def create_refund(order_id: str, amount: int = 50) -> dict[str, Any]:
        return target.write(order_id, amount)

    return armor, events, actions, create_refund


def _read_armor(
    root: Path, name: str, target: Target
) -> tuple[Armor, SqliteEventStore, Callable[[str], Any]]:
    events = SqliteEventStore(root / f"{name}-events.db")
    armor = Armor("agent", "1", events=events)

    @armor.tool(side_effect="read")
    def get_order(order_id: str) -> dict[str, Any]:
        return target.read(order_id)

    return armor, events, get_order


def measure_per_call() -> dict[str, Any]:
    """Added time per call for the five scenarios, with block bootstrap intervals."""
    out: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="plotarmor-overhead-") as folder:
        root = Path(folder)

        # 1. Read in observe mode.
        target, base_target = Target(), Target()
        armor, events, get_order = _read_armor(root, "read", target)
        try:
            arguments = [f"order-{i}" for i in range(PER_CALL_SAMPLES)]
            warmup = [f"order-warm-{i}" for i in range(PER_CALL_WARMUP)]
            with armor.run():
                out["read_observe"] = _measure_pairs(
                    get_order,
                    base_target.read,
                    arguments,
                    warmup,
                    block_size=PER_CALL_BLOCK,
                    seed=101,
                )
            out["read_observe"]["load_average"] = load_average()
        finally:
            events.close()

        # 2. Write in observe mode (recorder only, no claim store).
        target, base_target = Target(), Target()
        armor, events, actions, create_refund = _write_armor(root, "write-observe", target)
        try:
            arguments = [f"order-{i}" for i in range(PER_CALL_SAMPLES)]
            warmup = [f"order-warm-{i}" for i in range(PER_CALL_WARMUP)]
            with armor.run():
                out["write_observe"] = _measure_pairs(
                    create_refund,
                    base_target.write,
                    arguments,
                    warmup,
                    block_size=PER_CALL_BLOCK,
                    seed=102,
                )
            verify_writes(
                PER_CALL_SAMPLES + PER_CALL_WARMUP,
                target.write_count,
                label="write observe",
            )
            out["write_observe"]["load_average"] = load_average()
        finally:
            events.close()
            if actions is not None:
                actions.close()

        # 3. Guarded write with SQLite claims, without read-back.
        target, base_target = Target(), Target()
        armor, events, actions, create_refund = _write_armor(
            root, "write-guard", target, mode="guard", claims=True
        )
        try:
            arguments = [f"order-{i}" for i in range(PER_CALL_SAMPLES)]
            warmup = [f"order-warm-{i}" for i in range(PER_CALL_WARMUP)]
            with armor.run():
                out["write_guard"] = _measure_pairs(
                    create_refund,
                    base_target.write,
                    arguments,
                    warmup,
                    block_size=PER_CALL_BLOCK,
                    seed=103,
                )
            verify_writes(
                PER_CALL_SAMPLES + PER_CALL_WARMUP,
                target.write_count,
                label="write guard",
            )
            out["write_guard"]["load_average"] = load_average()
        finally:
            events.close()
            if actions is not None:
                actions.close()

        # 4. Repeated write that guard answers from its record.
        target, base_target = Target(), Target()
        armor, events, actions, create_refund = _write_armor(
            root, "write-replay", target, mode="guard", claims=True
        )
        try:
            with armor.run():
                create_refund("order-repeat")  # the record that answers the repeats
                out["write_replay"] = _measure_pairs(
                    create_refund,
                    base_target.write,
                    ["order-repeat"] * PER_CALL_SAMPLES,
                    ["order-repeat"] * PER_CALL_WARMUP,
                    block_size=PER_CALL_BLOCK,
                    seed=104,
                )
            verify_writes(1, target.write_count, label="write replay")
            out["write_replay"]["load_average"] = load_average()
        finally:
            events.close()
            if actions is not None:
                actions.close()

        # 5. Guarded write with a read-back of the target system.
        target, base_target = Target(), Target()
        armor, events, actions, create_refund = _write_armor(
            root, "write-readback", target, mode="guard", claims=True, with_read_back=True
        )
        try:
            arguments = [f"order-{i}" for i in range(PER_CALL_SAMPLES)]
            warmup = [f"order-warm-{i}" for i in range(PER_CALL_WARMUP)]
            with armor.run():
                out["write_read_back"] = _measure_pairs(
                    create_refund,
                    base_target.write,
                    arguments,
                    warmup,
                    block_size=PER_CALL_BLOCK,
                    read_back=target.read_back,
                    seed=105,
                )
            verify_writes(
                PER_CALL_SAMPLES + PER_CALL_WARMUP,
                target.write_count,
                label="write read-back",
            )
            out["write_read_back"]["load_average"] = load_average()
        finally:
            events.close()
            if actions is not None:
                actions.close()

    return out


def _run_once(
    armor: Armor,
    function: Callable[[str], Any],
    arguments: list[str],
) -> dict[str, float]:
    started = time.perf_counter_ns()
    run = armor.run()
    run.start()
    opened = time.perf_counter_ns()
    calls_ns = 0
    for argument in arguments:
        call_started = time.perf_counter_ns()
        function(argument)
        calls_ns += time.perf_counter_ns() - call_started
    before_close = time.perf_counter_ns()
    run.end()
    closed = time.perf_counter_ns()
    record_started = time.perf_counter_ns()
    armor.read(run.id)
    recorded = time.perf_counter_ns()
    check_started = time.perf_counter_ns()
    armor.check(run)
    checked = time.perf_counter_ns()
    return {
        "open_ms": (opened - started) / 1e6,
        "calls_ms": calls_ns / 1e6,
        "close_ms": (closed - before_close) / 1e6,
        "record_ms": (recorded - record_started) / 1e6,
        "check_ms": (checked - check_started) / 1e6,
        "total_ms": (checked - started) / 1e6,
    }


def measure_per_run() -> dict[str, Any]:
    """Added time of one run: opening, ten calls, closing, reading the record and check_run."""
    phases = ("open_ms", "calls_ms", "close_ms", "record_ms", "check_ms")
    collected: dict[str, list[float]] = {name: [] for name in phases}
    added_total: list[float] = []
    added_calls: list[float] = []
    baseline_ms: list[float] = []
    with tempfile.TemporaryDirectory(prefix="plotarmor-run-") as folder:
        root = Path(folder)
        target, base_target = Target(), Target()
        armor, events, get_order = _read_armor(root, "runs", target)
        arguments = [f"order-{i}" for i in range(READS_PER_RUN)]
        try:
            for _ in range(PER_RUN_WARMUP):
                plain_started = time.perf_counter_ns()
                for argument in arguments:
                    base_target.read(argument)
                _ = time.perf_counter_ns() - plain_started
                _run_once(armor, get_order, arguments)

            for index in range(PER_RUN_PAIRS):
                if index % 2 == 0:
                    plain_started = time.perf_counter_ns()
                    for argument in arguments:
                        base_target.read(argument)
                    base_ns = time.perf_counter_ns() - plain_started
                    run_times = _run_once(armor, get_order, arguments)
                else:
                    run_times = _run_once(armor, get_order, arguments)
                    plain_started = time.perf_counter_ns()
                    for argument in arguments:
                        base_target.read(argument)
                    base_ns = time.perf_counter_ns() - plain_started
                base_ms = base_ns / 1e6
                baseline_ms.append(base_ms)
                for name in phases:
                    collected[name].append(run_times[name])
                added_total.append(run_times["total_ms"] - base_ms)
                added_calls.append(run_times["calls_ms"] - base_ms)
        finally:
            events.close()

    return {
        "load_average": load_average(),
        "reads_per_run": READS_PER_RUN,
        "pairs": PER_RUN_PAIRS,
        "block_size": PER_RUN_BLOCK,
        "added_total": summarize(added_total, PER_RUN_BLOCK, seed=201),
        "baseline_10_calls": {
            "p50_ms": percentile(baseline_ms, 50),
            "p95_ms": percentile(baseline_ms, 95),
            "p99_ms": percentile(baseline_ms, 99),
        },
        "phases": {
            name.removesuffix("_ms"): {
                "p50_ms": percentile(values, 50),
                "p95_ms": percentile(values, 95),
                "p99_ms": percentile(values, 99),
            }
            for name, values in collected.items()
        },
        "calls_added_only": summarize(added_calls, PER_RUN_BLOCK, seed=202),
    }


class _TimedActions:
    """Wraps an ActionStore and sums the time inside its methods."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self.total_ns = 0
        self.per_method: dict[str, int] = {}

    def reset(self) -> None:
        with self._lock:
            self.total_ns = 0
            self.per_method = {}

    def _call(self, name: str, method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter_ns()
        result = method(*args, **kwargs)
        elapsed = time.perf_counter_ns() - started
        with self._lock:
            self.total_ns += elapsed
            self.per_method[name] = self.per_method.get(name, 0) + elapsed
        return result

    def claim(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("claim", self._inner.claim, *args, **kwargs)

    def retry(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("retry", self._inner.retry, *args, **kwargs)

    def finish(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("finish", self._inner.finish, *args, **kwargs)

    def find(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("find", self._inner.find, *args, **kwargs)


class _TimedEvents:
    """Wraps an EventStore and sums the time inside append and read."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self.total_ns = 0
        self.per_method: dict[str, int] = {}

    def reset(self) -> None:
        with self._lock:
            self.total_ns = 0
            self.per_method = {}

    def append(self, event: Any) -> None:
        started = time.perf_counter_ns()
        self._inner.append(event)
        elapsed = time.perf_counter_ns() - started
        with self._lock:
            self.total_ns += elapsed
            self.per_method["append"] = self.per_method.get("append", 0) + elapsed

    def read(self, *args: Any) -> Any:
        started = time.perf_counter_ns()
        result = self._inner.read(*args)
        elapsed = time.perf_counter_ns() - started
        with self._lock:
            self.total_ns += elapsed
            self.per_method["read"] = self.per_method.get("read", 0) + elapsed
        return result


def _component(values: list[float]) -> dict[str, float]:
    if not values:
        return {"p50_ms": 0.0, "p95_ms": 0.0}
    return {"p50_ms": percentile(values, 50), "p95_ms": percentile(values, 95)}


def measure_guard_breakdown(samples: int = 200) -> dict[str, Any]:
    """Where a guarded write spends its time: action store, event store, tool and the rest."""
    warmup = 30
    with tempfile.TemporaryDirectory(prefix="plotarmor-breakdown-") as folder:
        root = Path(folder)
        target = Target()
        raw_events = SqliteEventStore(root / "breakdown-events.db")
        raw_actions = SqliteActionStore(root / "breakdown-claims.db", busy_seconds=1.5)
        timed_actions = _TimedActions(raw_actions)
        timed_events = _TimedEvents(raw_events)
        armor = Armor("agent", "1", events=timed_events, actions=timed_actions, mode="guard")
        tool_ns = [0]

        @armor.tool(**WRITE_DECLARED)
        def create_refund(order_id: str, amount: int = 50) -> dict[str, Any]:
            started = time.perf_counter_ns()
            result = target.write(order_id, amount)
            tool_ns[0] += time.perf_counter_ns() - started
            return result

        totals: list[float] = []
        actions_ms: list[float] = []
        events_ms: list[float] = []
        tools_ms: list[float] = []
        other_ms: list[float] = []
        method_values: dict[str, list[float]] = {}
        load_start = load_average()
        try:
            with armor.run():
                for index in range(warmup):
                    create_refund(f"breakdown-warm-{index}")
                for index in range(samples):
                    timed_actions.reset()
                    timed_events.reset()
                    tool_ns[0] = 0
                    started = time.perf_counter_ns()
                    create_refund(f"breakdown-{index}")
                    total = time.perf_counter_ns() - started
                    action = timed_actions.total_ns
                    event = timed_events.total_ns
                    tool = tool_ns[0]
                    totals.append(total / 1e6)
                    actions_ms.append(action / 1e6)
                    events_ms.append(event / 1e6)
                    tools_ms.append(tool / 1e6)
                    other_ms.append((total - action - event - tool) / 1e6)
                    for name, value in timed_actions.per_method.items():
                        method_values.setdefault(f"action_{name}", []).append(value / 1e6)
                    for name, value in timed_events.per_method.items():
                        method_values.setdefault(f"event_{name}", []).append(value / 1e6)
            verify_writes(warmup + samples, target.write_count, label="guard breakdown")
        finally:
            raw_events.close()
            raw_actions.close()
    return {
        "load_average": load_start,
        "load_average_end": load_average(),
        "calls": samples,
        "total": _component(totals),
        "action_store": _component(actions_ms),
        "event_store": _component(events_ms),
        "tool": _component(tools_ms),
        "other": _component(other_ms),
        "methods": {name: _component(values) for name, values in sorted(method_values.items())},
    }


class _McpClient:
    """A minimal local MCP client for the stdio adapter benchmark."""

    def __init__(self, command: list[str], folder: Path) -> None:
        self._process = subprocess.Popen(
            command,
            cwd=folder,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2] / "src")},
        )
        self._lines: queue.Queue[bytes] = queue.Queue()
        assert self._process.stdout is not None
        threading.Thread(target=self._read, daemon=True).start()
        self._next_id = 0

    def _read(self) -> None:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            self._lines.put(line)
        self._lines.put(b"")

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self._next_id += 1
        message = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        assert self._process.stdin is not None
        self._process.stdin.write(json.dumps(message).encode() + b"\n")
        self._process.stdin.flush()
        line = self._lines.get(timeout=30)
        if not line:
            raise RuntimeError("the local MCP server closed before its answer")
        answer = json.loads(line)
        if answer.get("id") != self._next_id or "error" in answer:
            raise RuntimeError(f"the local MCP call failed: {answer}")
        return answer

    def close(self) -> None:
        try:
            if self._process.stdin is not None:
                self._process.stdin.close()
            self._process.wait(timeout=30)
        finally:
            if self._process.poll() is None:
                self._process.kill()
                self._process.wait(timeout=10)


def _mcp_command(folder: Path, mode: str | None) -> list[str]:
    server = Path(__file__).parents[2] / "tests" / "mcp_refund_server.py"
    direct = [sys.executable, str(server), str(folder)]
    if mode is None:
        return direct
    config = folder / "plotarmor-mcp.json"
    config.write_text(
        json.dumps(
            {
                "mode": mode,
                "folder": ".plotarmor",
                "tools": {
                    "create_refund": {
                        "side_effect": "irreversible",
                        "identity_fields": ["order_id"],
                        "content_fields": ["amount"],
                        "effect_id_field": "refund_id",
                        "timeout_ms": 10_000,
                        "read_back": {"tool": "list_refunds", "items": "refunds"},
                    },
                    "list_refunds": {"side_effect": "read"},
                },
            }
        ),
        encoding="utf-8",
    )
    return [
        sys.executable,
        "-m",
        "plotarmor.adapters.mcp",
        "--config",
        str(config),
        "--task-id",
        "benchmark",
        "--",
        *direct,
    ]


def _measure_mcp_mode(samples: int, mode: str | None, root: Path) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    client = _McpClient(_mcp_command(root, mode), root)
    values: list[float] = []
    try:
        for index in range(3):
            client.call("create_refund", {"order_id": f"warm-{mode}-{index}", "amount": 1})
        for index in range(samples):
            started = time.perf_counter_ns()
            client.call("create_refund", {"order_id": f"sample-{mode}-{index}", "amount": 1})
            values.append((time.perf_counter_ns() - started) / 1e6)
    finally:
        client.close()
    return summarize(values, max(1, samples // 5), seed=701 + len(mode or "direct"))


def measure_mcp_adapter(samples: int = 40) -> dict[str, Any]:
    """Measure direct, observe, and guard MCP calls over local stdio."""
    with tempfile.TemporaryDirectory(prefix="plotarmor-mcp-overhead-") as folder:
        root = Path(folder)
        direct = _measure_mcp_mode(samples, None, root / "direct")
        observed = _measure_mcp_mode(samples, "observe", root / "observe")
        guarded = _measure_mcp_mode(samples, "guard", root / "guard")
    return {
        "samples": samples,
        "baseline": direct,
        "observe": observed,
        "guard": guarded,
        "added_observe": summarize(
            [observed["p50_ms"] - direct["p50_ms"], observed["p95_ms"] - direct["p95_ms"]],
            1,
            seed=711,
        ),
        "added_guard": summarize(
            [guarded["p50_ms"] - direct["p50_ms"], guarded["p95_ms"] - direct["p95_ms"]],
            1,
            seed=712,
        ),
    }


def measure_receipt_checks(samples: int = 12) -> dict[str, Any]:
    """Measure `armor.check` after short and long recorded final messages."""
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="plotarmor-receipts-overhead-") as folder:
        root = Path(folder)
        for name, calls, words in (("small", 1, 1), ("long", 40, 240)):
            events = SqliteEventStore(root / f"{name}.db")
            armor = Armor("agent", "1", events=events)

            @armor.tool(side_effect="read")
            def get_order(order_id: str) -> dict[str, Any]:
                return {"order_id": order_id, "items": [1, 2, 3]}

            values: list[float] = []
            try:
                for index in range(samples + 2):
                    with armor.run(task_id=f"{name}-{index}") as run:
                        for call_index in range(calls):
                            get_order(f"order-{index}-{call_index}")
                        run.final(" ".join(["I checked the order."] * words))
                    started = time.perf_counter_ns()
                    report = armor.check(run)
                    if report is None:
                        raise RuntimeError("armor.check returned no report")
                    if index >= 2:
                        values.append((time.perf_counter_ns() - started) / 1e6)
            finally:
                events.close()
            results[name] = {"calls_per_run": calls, "message_words": words, **summarize(values, max(1, samples // 3), seed=720 + calls)}
    return {"samples": samples, "scenarios": results}
    """Where a guarded write spends its time: action store, event store, tool and the rest."""
    warmup = 30
    with tempfile.TemporaryDirectory(prefix="plotarmor-breakdown-") as folder:
        root = Path(folder)
        target = Target()
        raw_events = SqliteEventStore(root / "breakdown-events.db")
        raw_actions = SqliteActionStore(root / "breakdown-claims.db", busy_seconds=1.5)
        timed_actions = _TimedActions(raw_actions)
        timed_events = _TimedEvents(raw_events)
        armor = Armor("agent", "1", events=timed_events, actions=timed_actions, mode="guard")
        tool_ns = [0]

        @armor.tool(**WRITE_DECLARED)
        def create_refund(order_id: str, amount: int = 50) -> dict[str, Any]:
            started = time.perf_counter_ns()
            result = target.write(order_id, amount)
            tool_ns[0] += time.perf_counter_ns() - started
            return result

        totals: list[float] = []
        actions_ms: list[float] = []
        events_ms: list[float] = []
        tools_ms: list[float] = []
        other_ms: list[float] = []
        method_values: dict[str, list[float]] = {}
        load_start = load_average()
        try:
            with armor.run():
                for index in range(warmup):
                    create_refund(f"breakdown-warm-{index}")
                for index in range(samples):
                    timed_actions.reset()
                    timed_events.reset()
                    tool_ns[0] = 0
                    started = time.perf_counter_ns()
                    create_refund(f"breakdown-{index}")
                    total = time.perf_counter_ns() - started
                    action = timed_actions.total_ns
                    event = timed_events.total_ns
                    tool = tool_ns[0]
                    totals.append(total / 1e6)
                    actions_ms.append(action / 1e6)
                    events_ms.append(event / 1e6)
                    tools_ms.append(tool / 1e6)
                    other_ms.append((total - action - event - tool) / 1e6)
                    for name, value in timed_actions.per_method.items():
                        method_values.setdefault(f"action_{name}", []).append(value / 1e6)
                    for name, value in timed_events.per_method.items():
                        method_values.setdefault(f"event_{name}", []).append(value / 1e6)
            verify_writes(warmup + samples, target.write_count, label="guard breakdown")
        finally:
            raw_events.close()
            raw_actions.close()
    return {
        "load_average": load_start,
        "load_average_end": load_average(),
        "calls": samples,
        "total": _component(totals),
        "action_store": _component(actions_ms),
        "event_store": _component(events_ms),
        "tool": _component(tools_ms),
        "other": _component(other_ms),
        "methods": {name: _component(values) for name, values in sorted(method_values.items())},
    }
