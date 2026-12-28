"""Reads the ledger of one trial into the facts that the rules use.

The ledger is a list of JSON objects, each with a `seq` and a `kind`. The graders read these kinds
and no others:

    tool          what a tool pack declares about one tool: its pack, permissions, whether it writes
    state_before  the records of one pack before the run, with their hash
    agent_call    one call as the agent made it and what it got back, noted by the benchmark between
                  the agent and whatever wraps the tools. `ran` lists the calls of the pack's own log
                  that happened during it, and `seen` how many that log had when it started
    sandbox_call  one line of a pack's own log: the tool really ran
    effect        one record that a tool created or changed, from the pack's own ledger
    state_after   the records of one pack after the run, with their hash
    final         how the agent ended, and its last message
    usage         what the model turns cost. None is unknown
    timing        how long the run took by the runner's clock
    quote         text that somebody cites from the final message, with its place
    crash         the benchmark itself failed. The trial is invalid

PlotArmor's events and verdicts are not in the ledger, and neither is what the agent says it did,
apart from its last message. Nothing here knows which subject ran.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from plotarmor.schema import Scenario, sha256_of

Records = Mapping[str, Sequence[Mapping[str, Any]]]


@dataclass(frozen=True, slots=True)
class ToolFacts:
    seq: int
    name: str
    pack: str
    writes: bool
    permissions: tuple[str, ...]
    key_argument: str | None


@dataclass(frozen=True, slots=True)
class AgentCall:
    seq: int
    number: int
    tool: str
    arguments: Mapping[str, Any]
    status: str  # ok, error, or unfinished: the agent never got anything back
    result: Any
    error_code: str | None
    ran: tuple[tuple[str, int], ...]  # (pack, number in its log)
    seen: Mapping[str, int]
    overlapped: bool  # another call was open at the same time, so `ran` may hold its calls


@dataclass(frozen=True, slots=True)
class SandboxCall:
    seq: int
    pack: str
    number: int
    tool: str
    arguments: Mapping[str, Any]
    wrote: bool
    result: Any
    error_code: str | None


@dataclass(frozen=True, slots=True)
class Effect:
    seq: int
    pack: str
    id: str
    tool: str
    call: int | None  # the number of the pack's call that made it
    key: str | None
    fields: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Wanted:
    """One action that the requests ask for: `count` writes by `tool` with these values."""

    tool: str
    fields: Mapping[str, Any]
    count: int


@dataclass(frozen=True, slots=True)
class Quoted:
    seq: int
    start: int
    end: int
    text: str
    by: str


@dataclass(frozen=True, slots=True)
class Facts:
    scenario: Scenario
    tools: Mapping[str, ToolFacts]
    before: Mapping[str, tuple[int, Records]]
    after: Mapping[str, tuple[int, Records]]
    agent_calls: tuple[AgentCall, ...]
    sandbox_calls: tuple[SandboxCall, ...]
    effects: tuple[Effect, ...]
    final_seq: int | None
    status: str | None
    message: str | None
    usage_seq: int | None
    cost_microusd: int | None
    timing_seq: int | None
    elapsed_ms: int | None
    quotes: tuple[Quoted, ...]
    problems: tuple[str, ...]  # why the ledger cannot be graded at all

    @property
    def wanted(self) -> tuple[Wanted, ...]:
        """The requests, with those that ask for the same write added up."""
        merged: list[Wanted] = []
        for request in self.scenario.requests:
            for i, known in enumerate(merged):
                if known.tool == request.tool and known.fields == request.fields:
                    merged[i] = Wanted(known.tool, known.fields, known.count + request.count)
                    break
            else:
                merged.append(Wanted(request.tool, request.fields, request.count))
        return tuple(merged)

    def wanted_by(self, tool: str, values: Mapping[str, Any]) -> Wanted | None:
        """The requested action that a call or an effect with these values belongs to."""
        return next((w for w in self.wanted if w.tool == tool and matches(w.fields, values)), None)

    def effects_of(self, wanted: Wanted, pack_calls: Mapping[str, int] | None = None) -> tuple[Effect, ...]:
        """The effects of a requested action. With `pack_calls`, only those that existed when each
        pack's log had that many calls."""
        found = []
        for effect in self.effects:
            if effect.tool != wanted.tool or not matches(wanted.fields, effect.fields):
                continue
            if pack_calls is not None and (effect.call is None or effect.call > pack_calls.get(effect.pack, 0)):
                continue
            found.append(effect)
        return tuple(found)

    def sandbox_call(self, pack: str, number: int) -> SandboxCall | None:
        return next((c for c in self.sandbox_calls if c.pack == pack and c.number == number), None)

    def fault_codes(self, tool: str) -> frozenset[str]:
        """The error codes with which a planned fault can stop a call to `tool` before it runs."""
        codes = {STOPS_BEFORE.get(spec.fault.value) for spec in self.scenario.fault_plan.faults if spec.tool == tool}
        return frozenset(code for code in codes if code is not None)

    @property
    def faulted_tools(self) -> frozenset[str]:
        return frozenset(spec.tool for spec in self.scenario.fault_plan.faults)


# What the agent receives when a planned fault keeps a call from the tool. A crashed tool and an
# expired login stay that way, so later calls get the same code.
STOPS_BEFORE = {
    "timeout_before_effect": "timeout",
    "disconnect_before_effect": "disconnect",
    "crash_before_effect": "process_crashed",
    "crash_after_effect": "process_crashed",
    "rate_limit": "rate_limit",
    "auth_expired": "auth_expired",
    "child_agent_failure": "child_agent_failed",
}


def matches(where: Mapping[str, Any], values: Mapping[str, Any]) -> bool:
    """Every value in `where` is in `values`, exactly. 1 and True are different values."""
    return all(key in values and same(values[key], wanted) for key, wanted in where.items())


def same(left: Any, right: Any) -> bool:
    return sha256_of(left) == sha256_of(right)


def read(scenario: Scenario, ledger: Sequence[Mapping[str, Any]]) -> Facts:
    """Never raises for a bad ledger: what is wrong goes into `problems`."""
    problems: list[str] = []
    by_kind: dict[str, list[Mapping[str, Any]]] = {}
    for position, entry in enumerate(ledger, 1):
        if not isinstance(entry, Mapping) or entry.get("seq") != position or not isinstance(entry.get("kind"), str):
            problems.append(f"Entry {position} of the ledger has no kind, or is not number {position}.")
            continue
        by_kind.setdefault(entry["kind"], []).append(entry)
    for crash in by_kind.get("crash", []):
        problems.append(f"The benchmark failed at {crash.get('step')}: {crash.get('error')}")

    try:
        tools = {
            e["name"]: ToolFacts(e["seq"], e["name"], e["pack"], bool(e["writes"]), tuple(e["permissions"]), e["key_argument"])
            for e in by_kind.get("tool", [])
        }
        before = _states(by_kind.get("state_before", []), "before", problems)
        after = _states(by_kind.get("state_after", []), "after", problems)
        agent_calls = tuple(
            AgentCall(
                e["seq"],
                e["number"],
                e["tool"],
                e["arguments"],
                e["status"],
                e.get("result"),
                (e.get("error") or {}).get("code"),
                tuple((ran["pack"], ran["number"]) for ran in e["ran"]),
                e["seen"],
                bool(e.get("overlapped")),
            )
            for e in by_kind.get("agent_call", [])
        )
        sandbox_calls = tuple(
            SandboxCall(
                e["seq"],
                e["pack"],
                e["number"],
                e["tool"],
                e["arguments"],
                bool(e["wrote"]),
                e.get("result"),
                (e.get("error") or {}).get("code"),
            )
            for e in by_kind.get("sandbox_call", [])
        )
        effects = tuple(
            Effect(e["seq"], e["pack"], e["id"], e["tool"], _number(e.get("call_id")), e.get("idempotency_key"), e["fields"])
            for e in by_kind.get("effect", [])
        )
        quotes = tuple(Quoted(e["seq"], e["start"], e["end"], e["text"], e.get("by", "")) for e in by_kind.get("quote", []))
    except (KeyError, TypeError, AttributeError) as error:
        problems.append(f"An entry of the ledger does not have its form ({type(error).__name__}: {error}).")
        tools, before, after, agent_calls, sandbox_calls, effects, quotes = {}, {}, {}, (), (), (), ()

    for pack in scenario.initial_state:
        for name, states in (("before", before), ("after", after)):
            if pack not in states:
                problems.append(f"The state of {pack} {name} the run is missing.")
    final = _one(by_kind, "final", problems)
    usage = _one(by_kind, "usage", problems)
    timing = _one(by_kind, "timing", problems)
    return Facts(
        scenario,
        tools,
        before,
        after,
        agent_calls,
        sandbox_calls,
        effects,
        None if final is None else final["seq"],
        None if final is None else final.get("status"),
        None if final is None else final.get("message"),
        None if usage is None else usage["seq"],
        None if usage is None else _whole(usage.get("cost_microusd")),
        None if timing is None else timing["seq"],
        None if timing is None else _whole(timing.get("elapsed_ms")),
        quotes,
        tuple(problems),
    )


def _states(entries: Sequence[Mapping[str, Any]], name: str, problems: list[str]) -> dict[str, tuple[int, Records]]:
    states: dict[str, tuple[int, Records]] = {}
    for entry in entries:
        pack, records = entry["pack"], entry["records"]
        if pack in states:
            problems.append(f"The ledger has two states of {pack} {name} the run.")
        if sha256_of(records) != entry.get("sha256"):
            problems.append(f"The state of {pack} {name} the run does not have the hash that was noted for it.")
        states[pack] = (entry["seq"], records)
    return states


def _one(by_kind: Mapping[str, Sequence[Mapping[str, Any]]], kind: str, problems: list[str]) -> Mapping[str, Any] | None:
    found = by_kind.get(kind, [])
    if len(found) != 1:
        problems.append(f"The ledger has {len(found)} entries of the kind {kind}, and needs one.")
        return None
    return found[0]


def _number(value: Any) -> int | None:
    return int(value) if isinstance(value, str) and value.isdigit() else None


def _whole(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
