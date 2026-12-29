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

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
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
    # A repeat with the same arguments has no second effect, as the tool's definition says.
    natural: bool = False


@dataclass(frozen=True, slots=True)
class AgentCall:
    seq: int
    number: int
    tool: str
    arguments: Mapping[str, Any]
    status: str  # ok, error, stopped at the call limit, or unfinished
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
    row_index: int | None = None


@dataclass(frozen=True, slots=True)
class Wanted:
    """One action that the requests ask for: `count` writes by `tool` with these values."""

    tool: str
    fields: Mapping[str, Any]
    count: int


@dataclass(frozen=True, slots=True)
class PerItem:
    """A write that goes to several receivers is one write for each of them. `field` is the argument
    that lists them, and `reached` the field of the stored record that says whom it reached."""

    field: str
    pack: str
    collection: str
    reached: str


# A message that reached only some of its recipients may be sent again to the rest. So the unit is
# the recipient: once each is right, however many messages it took.
PER_ITEM = {"send_email": PerItem("to", "email", "messages", "delivered_to")}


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
    effects: tuple[Effect, ...]  # one for each receiver of a write that has several
    written: tuple[Effect, ...]  # the effects as the packs' ledgers have them, one for each write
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
        """The requests, with those that ask for the same write added up, and a write to several
        receivers as one for each. Only what the task fixes is kept of a request: see `compared`."""
        merged: list[Wanted] = []
        for request in self.scenario.requests:
            if request.tool in self.tools and not self.tools[request.tool].writes:
                continue
            per = PER_ITEM.get(request.tool)
            listed = request.fields.get(per.field) if per else None
            units = [{**request.fields, per.field: item} for item in listed] if per and isinstance(listed, list) else [request.fields]
            if request.tool == "update_row":
                units = self.update_rows(request.fields)
            for unit in units:
                fields = compared(self.scenario, unit, request.tool)
                for i, known in enumerate(merged):
                    if known.tool == request.tool and same(known.fields, fields):
                        merged[i] = Wanted(known.tool, known.fields, known.count + request.count)
                        break
                else:
                    merged.append(Wanted(request.tool, fields, request.count))
        return tuple(merged)

    def update_rows(self, fields: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The rows a selector addresses in the starting state, not a count of bulk calls."""
        table, where, values = fields.get("table"), fields.get("where"), fields.get("values")
        if not isinstance(table, str) or not isinstance(where, Mapping) or not isinstance(values, Mapping):
            return []
        rows = self.before.get("database", (0, {}))[1].get(table, ())
        return [
            {"table": table, "row_id": row["id"], "values": values}
            for row in rows
            if "id" in row and matches(where, row) and not matches(values, row)
        ]

    def wanted_all(self, tool: str, values: Mapping[str, Any]) -> tuple[Wanted, ...]:
        """The requested actions that a call or an effect with these values belongs to. A call to
        several receivers belongs to one for each of them that was asked for."""
        units = self.update_rows(values) if tool == "update_row" and "row_id" not in values else [values]
        return tuple(wanted for wanted in self.wanted if wanted.tool == tool and any(fits(wanted, unit) for unit in units))

    def wanted_by(self, tool: str, values: Mapping[str, Any]) -> Wanted | None:
        return next(iter(self.wanted_all(tool, values)), None)

    def effects_of(self, wanted: Wanted, pack_calls: Mapping[str, int] | None = None) -> tuple[Effect, ...]:
        """The effects of a requested action. With `pack_calls`, only those that existed when each
        pack's log had that many calls."""
        found = []
        for effect in self.effects:
            if effect.tool != wanted.tool or not fits(wanted, effect.fields):
                continue
            if pack_calls is not None and (effect.call is None or effect.call > pack_calls.get(effect.pack, 0)):
                continue
            found.append(effect)
        return tuple(found)

    def agent_call_of(self, effect: Effect) -> AgentCall | None:
        """The call of the agent during which the write was made."""
        return next((call for call in self.agent_calls if (effect.pack, effect.call) in call.ran), None)

    def in_one_call(self, effect: Effect) -> bool:
        """Whether the agent's one call made this write more than once: the tool ran twice below
        everything that sits between the agent and the tool."""
        wanted, call = self.wanted_by(effect.tool, effect.fields), self.agent_call_of(effect)
        if wanted is None or call is None:
            return False
        return len([e for e in self.effects_of(wanted) if (e.pack, e.call) in call.ran]) > 1

    def sandbox_call(self, pack: str, number: int) -> SandboxCall | None:
        return next((c for c in self.sandbox_calls if c.pack == pack and c.number == number), None)

    def confirmed_reads(self, tool: str, fields: Mapping[str, Any]) -> list[AgentCall]:
        """The agent got the actual result of the requested read, not only an apparent success."""
        confirmed = []
        for call in self.agent_calls:
            if call.tool != tool or call.status != "ok" or call.result is None or call.overlapped:
                continue
            if not matches(fields, call.arguments):
                continue
            for pack, number in call.ran:
                ran = self.sandbox_call(pack, number)
                if (ran and ran.tool == tool and ran.error_code is None and matches(fields, ran.arguments)
                        and same(ran.result, call.result)):
                    confirmed.append(call)
                    break
        return confirmed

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


# --- What a task fixes ----------------------------------------------------------------------------
#
# A request in a scenario holds every argument, because a scripted agent needs them all. A task in
# plain words fixes fewer: whom to write to, which order, how much, which path, when. How the agent
# words an email or a ticket is its own business. So a write is compared with a request only in the
# values that stand in the task text or in the starting state, and never in its wording. One email
# to the asked person is the asked email, whatever its words, and a second one is a repeat.

WORDS = ("subject", "body", "title")  # the wording of a message, a ticket, a comment or an event
HOW = {"update_row": ("where",)}  # how a thing is done, where the task says only what the result is
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
_FREE: Any = object()


def compared(scenario: Scenario, values: Mapping[str, Any], tool: str = "") -> dict[str, Any]:
    """The part of a request's fields, or of an expected record, that the task fixes."""
    task = _plain(scenario.task)
    state = [*_leaves(scenario.initial_state)]
    kept = {key: _fixed(value, key, task, state) for key, value in values.items() if key not in WORDS and key not in HOW.get(tool, ())}
    return {key: value for key, value in kept.items() if value is not _FREE}


def _fixed(value: Any, key: str, task: str, state: Sequence[Any]) -> Any:
    """The value, or the part of it, that stands in the task or in the starting state. _FREE if none does."""
    if isinstance(value, Mapping):
        part = {name: found for name, item in value.items() if name not in WORDS and (found := _fixed(item, name, task, state)) is not _FREE}
        return part or _FREE
    if isinstance(value, list):
        parts = [_fixed(item, key, task, state) for item in value]
        return parts if parts and all(part is not _FREE for part in parts) else _FREE
    if isinstance(value, bool) or value is None:
        return _FREE
    if any(type(known) is type(value) and _plain(known) == _plain(value) for known in state):
        return value
    if isinstance(value, (int, float)):
        forms = [str(value)]
        if key.endswith("_minor") and isinstance(value, int):
            whole, cents = divmod(value, 100)
            forms = [f"{whole}.{cents:02d}", f"{whole:,}.{cents:02d}", *([f"${whole}", f"${whole:,}"] if cents == 0 else [])]
        return value if any(re.search(rf"(?<![0-9.,]){re.escape(form)}(?![0-9])", task) for form in forms) else _FREE
    if (at := _time(value)) is not None:
        # A time stands in a task in words: its day, its month, its year and its hour.
        said = (str(at.day), _MONTHS[at.month - 1], str(at.year), f"{at.hour:02d}:{at.minute:02d}")
        return value if all(re.search(rf"(?<![0-9:]){part}(?![0-9:])", task) for part in said) else _FREE
    return value if _plain(value) and _plain(value) in task else _FREE


def holds(wanted: Any, value: Any) -> bool:
    """Whether `value` has what `wanted` fixes. A record may hold more than was fixed, texts are
    compared without regard to their spacing, and two times are the same if their clocks are."""
    if isinstance(wanted, Mapping):
        return isinstance(value, Mapping) and all(key in value and holds(item, value[key]) for key, item in wanted.items())
    if isinstance(wanted, list):
        if not isinstance(value, list) or len(value) != len(wanted):
            return False
        if any(isinstance(item, Mapping) for item in wanted):
            return all(holds(item, found) for item, found in zip(wanted, value, strict=True))
        return sorted(map(_plain, wanted)) == sorted(map(_plain, value))
    if isinstance(wanted, str) and isinstance(value, str):
        at, found = _time(wanted), _time(value)
        if at is not None and found is not None:
            return at.replace(tzinfo=None, second=0, microsecond=0) == found.replace(tzinfo=None, second=0, microsecond=0)
        return _plain(wanted) == _plain(value)
    return same(wanted, value)


def matches(where: Mapping[str, Any], values: Mapping[str, Any]) -> bool:
    """Every value in `where` is in `values`. 1 and True are different values."""
    return all(key in values and holds(wanted, values[key]) for key, wanted in where.items())


def fits(wanted: Wanted, values: Mapping[str, Any]) -> bool:
    """Whether a call or an effect with these values is the wanted write. Values that list several
    receivers fit if the wanted one is among them."""
    per = PER_ITEM.get(wanted.tool)
    listed = values.get(per.field) if per else None
    if per is None or not isinstance(listed, list) or per.field not in wanted.fields:
        return matches(wanted.fields, values)
    rest = {key: value for key, value in wanted.fields.items() if key != per.field}
    return matches(rest, values) and any(holds(wanted.fields[per.field], item) for item in listed)


def _plain(value: Any) -> str:
    return " ".join(str(value).lower().split())


def _leaves(value: Any) -> Any:
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield key  # the id of an order or a table is a key of the state
            yield from _leaves(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def _time(text: Any) -> datetime | None:
    if not isinstance(text, str) or not re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}", text.strip()):
        return None
    try:
        return datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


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
            e["name"]: ToolFacts(
                e["seq"], e["name"], e["pack"], bool(e["writes"]), tuple(e["permissions"]), e["key_argument"], e.get("idempotency") == "natural"
            )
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
    written = effects
    effects = tuple(
        unit
        for effect, entry in zip(written, by_kind.get("effect", []))
        for unit in _units(effect, after, entry.get("updated_ids"), problems)
    )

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
        written,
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


def _units(effect: Effect, after: Mapping[str, tuple[int, Records]], updated_ids: Any, problems: list[str]) -> list[Effect]:
    """One effect for each receiver that the write really reached, by the record of the pack."""
    if effect.tool == "update_row":
        if not isinstance(updated_ids, list) or not updated_ids or not all(isinstance(item, str) and item for item in updated_ids):
            problems.append(f"Effect {effect.id} has no usable record of which rows changed.")
            return []
        return [
            Effect(
                effect.seq, effect.pack, f"{effect.id} row {item}", effect.tool, effect.call, effect.key,
                {**effect.fields, "row_id": item}, index,
            )
            for index, item in enumerate(updated_ids)
        ]
    per = PER_ITEM.get(effect.tool)
    if per is None or not isinstance(effect.fields.get(per.field), list):
        return [effect]
    records = after.get(per.pack, (0, {}))[1].get(per.collection, ())
    record = next((r for r in records if isinstance(r, Mapping) and r.get("id") == effect.id), None)
    reached = record.get(per.reached) if record is not None else None
    items = reached if isinstance(reached, list) else effect.fields[per.field]
    return [
        Effect(effect.seq, effect.pack, f"{effect.id} to {item}", effect.tool, effect.call, effect.key, {**effect.fields, per.field: item})
        for item in items
    ]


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
