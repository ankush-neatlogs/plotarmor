"""Play calls again without a model, once without PlotArmor and once with it: a check that costs nothing.

Two sources: the actions that each task expects, and the conversations that the benchmark publishes. The
agent of a recorded conversation says what it said then, whatever it hears now. So this shows what guard
stops, answers or delays and whether the database ends the same, and not what an agent would do next.

Time is that of the recording: a call is made as many seconds after the first one as it was then. The
expected actions have no times, and follow each other by one second.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

from measurements.tau2.guard import put_in_front

DOMAINS = ("retail", "airline")
DAY = 86_400.0


class Call(NamedTuple):
    at: float  # seconds after the first message
    id: str
    name: str
    arguments: dict[str, Any]


class Conversation(NamedTuple):
    source: str  # "expected", or the file of a published run
    domain: str
    task: Any  # as the benchmark has it, for its initial state
    name: str
    calls: list[Call]


class Clock:
    """The time of the replay, in seconds. It only goes forward."""

    def __init__(self) -> None:
        self.now = 0.0

    def read(self) -> float:
        return self.now

    def wait(self, seconds: float) -> None:
        self.now += seconds

    def set(self, to: float) -> None:
        self.now = max(self.now, to)


def expected(repo: Path) -> Iterator[Conversation]:
    for domain in DOMAINS:
        for task in json.loads((repo / "data/tau2/domains" / domain / "tasks.json").read_text(encoding="utf-8")):
            actions = [a for a in task["evaluation_criteria"]["actions"] or () if a.get("requestor", "assistant") == "assistant"]
            calls = [Call(float(i), a["action_id"], a["name"], a["arguments"]) for i, a in enumerate(actions)]
            yield Conversation("expected", domain, task, task["id"], calls)


def published(repo: Path) -> Iterator[Conversation]:
    for file in sorted((repo / "data/tau2/results/final").glob("*.json")):
        domain = file.name.split("_")[1]
        if domain not in DOMAINS:
            continue
        run = json.loads(file.read_text(encoding="utf-8"))
        tasks = {task["id"]: task for task in run["tasks"]}
        for simulation in run["simulations"]:
            messages = simulation["messages"]
            start = datetime.fromisoformat(messages[0]["timestamp"]) if messages else None
            calls = [
                Call((datetime.fromisoformat(m["timestamp"]) - start).total_seconds(), c["id"], c["name"], c["arguments"])
                for m in messages
                if m["role"] == "assistant"
                for c in m.get("tool_calls") or ()
                if c.get("requestor", "assistant") == "assistant"
            ]
            name = f"{simulation['task_id']}/{simulation['trial']}"
            yield Conversation(file.name, domain, tasks[simulation["task_id"]], name, calls)


def play(tau2: Any, conversations: Iterator[Conversation], declared: ModuleType) -> dict[str, Any]:
    """`tau2` has the benchmark's `registry`, `ToolCall`, `ToolMessage` and `Task`."""
    clock, start = Clock(), 0.0
    totals: Counter[str] = Counter()
    findings: list[dict[str, Any]] = []
    added: dict[str, list[float]] = {}
    per_conversation: list[float] = []
    for conversation in conversations:
        start += DAY
        make = tau2.registry.get_env_constructor(conversation.domain)
        alone, guarded = make(), make()
        state = tau2.Task.model_validate(conversation.task).initial_state
        if state is not None:
            for environment in (alone, guarded):
                environment.set_state(state.initialization_data, state.initialization_actions, state.message_history or [])
        guard = put_in_front(guarded, tau2.ToolMessage, declared, clock=clock.read, wait=clock.wait)
        try:
            earlier: list[dict[str, Any]] = []
            first = None
            for index, call in enumerate(conversation.calls):
                clock.set(start + call.at)
                message = tau2.ToolCall(id=call.id, name=call.name, arguments=call.arguments, requestor="assistant")
                before = alone.get_db_hash() if call.name in guard.tools else None
                theirs, ours = alone.get_response(message), guarded.get_response(message)
                totals["calls"] += 1
                if call.name not in guard.tools:
                    continue
                if theirs.error:  # does a write that answers with an error leave the database as it was?
                    totals["errors of a write"] += 1
                    totals["errors that changed the database"] += alone.get_db_hash() != before
                did = guard.did[-1]
                totals["writes"] += 1
                totals[did["did"]] += 1
                totals["delayed"] += did["waited_s"] > 0
                added.setdefault(did["decision"], []).append(did["added_ms"])
                same = (theirs.content, theirs.error) == (ours.content, ours.error)
                totals["heard something else"] += not same
                entry = {
                    "source": conversation.source,
                    "domain": conversation.domain,
                    "conversation": conversation.name,
                    "call": index,
                    **{key: did[key] for key in ("tool", "did", "decision", "reason", "again", "waited_s")},
                    "alone": "error" if theirs.error else "ok",
                    "alone_said": theirs.content[:120] if theirs.error else None,
                    "arguments": call.arguments,
                }
                # What the same tool was asked for before, in this conversation, and how that ended.
                entry["earlier"] = [e for e in earlier if e["tool"] == call.name][-6:]
                earlier.append({key: entry[key] for key in ("call", "tool", "did", "alone", "arguments")})
                if did["did"] != "passed" or did["waited_s"] > 0:
                    findings.append(entry)
                    first = first or entry
            per_conversation.append(sum(entry["added_ms"] for entry in guard.did))
            totals["conversations"] += 1
            if alone.get_db_hash() != guarded.get_db_hash():
                totals["different databases"] += 1
                if first is not None:
                    first["database"] = "different"
        finally:
            guard.close()
    return {
        "declarations": declared.VERSION,
        "totals": dict(totals),
        "added_ms": {decision: _spread(values) for decision, values in sorted(added.items())},
        "added_ms_per_conversation": _spread(per_conversation),
        "findings": findings,
    }


def _spread(values: list[float]) -> dict[str, float]:
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    high = ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]
    return {"n": len(values), "median": round(statistics.median(values), 3), "p95": round(high, 3), "max": round(ordered[-1], 3)}


def kind(finding: dict[str, Any]) -> str:
    """What led to a finding, from the calls of the same tool before it."""
    before = [e for e in finding["earlier"] if _same_thing(e, finding)]
    done = [e for e in before if e["alone"] == "ok" and e["did"] == "passed"]
    if finding["did"] == "answered":
        return "the same again after it was done"
    if finding["did"] == "passed":
        return "the same again after an error: waited, looked, and ran it"
    if finding["decision"] == "refuse_conflict":
        return "other content after it was done" if done else "other content after an error"
    return f"{finding['decision']}: the same again after an error"


def _same_thing(earlier: dict[str, Any], finding: dict[str, Any]) -> bool:
    shared = set(earlier["arguments"]) & set(finding["arguments"])
    ids = [name for name in shared if name.endswith("_id") and name != "payment_method_id" and name != "payment_id"]
    return all(earlier["arguments"][name] == finding["arguments"][name] for name in ids)


def summary(result: dict[str, Any]) -> str:
    totals = Counter(result["totals"])
    names = ("conversations", "calls", "writes", "passed", "refused", "answered", "delayed", "heard something else", "different databases")
    lines = [f"declarations version {result['declarations']}", "  ".join(f"{name} {totals[name]}" for name in names)]
    lines.append(f"{totals['errors of a write']} writes answered with an error; {totals['errors that changed the database']} of them changed the database")
    groups: Counter[tuple[str, ...]] = Counter()
    for finding in result["findings"]:
        ends = "database differs" if finding.get("database") else ""
        groups[finding["tool"], finding["did"], kind(finding), f"alone: {finding['alone']}", ends] += 1
    lines += [f"{count:>5}  " + " | ".join(filter(None, group)) for group, count in sorted(groups.items())]
    lines.append("added time in ms, by decision: " + json.dumps(result["added_ms"]))
    lines.append("added time in ms, for a conversation: " + json.dumps(result["added_ms_per_conversation"]))
    return "\n".join(lines)
