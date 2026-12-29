"""Helpers shared by the check modules: lookups, evidence, plain wording and status order."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import reduce
from itertools import islice
from operator import and_, or_
from typing import Any

from plotarmor.contract import (
    CHECKS,
    Call,
    Citer,
    Effect,
    Evidence,
    Finding,
    Request,
    Run,
    SideEffect,
    Source,
    Status,
    canonical_json,
)

# When several records are involved, the check takes the first of these that occurs.
_WORST_FIRST = (Status.NOT_MET, Status.INCONCLUSIVE, Status.NOT_ASSESSED, Status.MET, Status.NOT_APPLICABLE)

# One summary or receipt names and cites at most this many records or fields. Without a limit, the
# result of a run could grow with the square of its size.
SHOWN = 10
_SHORT = 200  # characters


@dataclass(frozen=True, slots=True)
class Conflict:
    """A call and an effect that disagree, or an ok call whose effect is not there."""

    call: Call
    effect: Effect | None


@dataclass(frozen=True, slots=True)
class Part:
    """What one call or record says about a check. `finding` combines the parts."""

    status: Status
    summary: str
    evidence: tuple[Evidence, ...] = ()
    missing: tuple[str, ...] = ()


class Facts:
    """The run, with the lookups and the evidence builder that the checks share."""

    def __init__(self, run: Run) -> None:
        self.run = run
        self._citer = Citer(run)
        self._cited: dict[tuple[Source, str | None, str], Evidence] = {}
        self._short: dict[tuple[Source, str | None, str], bool] = {}
        self.tools = {tool.name: tool for tool in run.tools}
        self.calls = {call.id: call for call in run.calls}
        self.effects = {effect.id: effect for effect in run.effects or ()}
        self.effects_of_call: dict[str | None, list[Effect]] = {}
        for effect in run.effects or ():
            self.effects_of_call.setdefault(effect.call_id, []).append(effect)
        self.requests_of_tool: dict[str, list[Request]] = {}
        for request in run.requests or ():
            self.requests_of_tool.setdefault(request.tool, []).append(request)
        self._written = (
            {tool.name for tool in run.tools if tool.side_effect is SideEffect.WRITE}
            | set(run.policy.identity_fields)
            | {effect.tool for effect in run.effects or ()}
        )

    def cite(self, source: Source, id: str | None, *paths: str) -> tuple[Evidence, ...]:
        for path in paths:
            actual = "id" if source is Source.EFFECTS and path == "fields.effect_id" else path
            if (source, id, actual) not in self._cited:
                self._cited[source, id, actual] = self._citer.cite(source, id, actual)
        return tuple(self._cited[source, id, "id" if source is Source.EFFECTS and path == "fields.effect_id" else path] for path in paths)

    def short(self, items: tuple[Evidence, ...]) -> tuple[Evidence, ...]:
        """Leave out long values. For evidence that several receipts or findings repeat."""
        out = []
        for item in items:
            key = (item.source, item.id, item.path)
            if key not in self._short:
                self._short[key] = len(canonical_json(item.value)) <= _SHORT
            if self._short[key]:
                out.append(item)
        return tuple(out)

    def writes(self, tool: str) -> bool:
        """Whether anything recorded says the tool writes, even if its contract says it reads."""
        return tool in self._written

    def status_state(self, tool: str, fields: Mapping[str, Any]) -> str | None:
        """Classify a record only when the tool declares its status values."""
        declared = self.tools.get(tool)
        status = None if declared is None else declared.status
        if status is None:
            return None
        value = fields.get(status["field"])
        if any(same(value, item) for item in status["done"]):
            return "done"
        if any(same(value, item) for item in status["failed"]):
            return "failed"
        return "unknown"

    def legacy_failed(self, tool: str, fields: Mapping[str, Any]) -> str | None:
        """Find the old open point without changing the RCPT-005 claim rule."""
        declared = self.tools.get(tool)
        if declared is not None and declared.status is not None:
            return None
        for name in ("status", "state"):
            value = fields.get(name)
            if isinstance(value, str) and "failed" in value.casefold().replace("_", " ").replace("-", " ").split():
                return name
        return None

    def status_detail(self, tool: str) -> tuple[str, tuple[Any, ...], tuple[Any, ...]] | None:
        declared = self.tools.get(tool)
        if declared is None or declared.status is None:
            return None
        status = declared.status
        return status["field"], tuple(status["done"]), tuple(status["failed"])

    def key_of(self, effect: Effect) -> str | None:
        """The key the effect was written under: its own, or else that of the call it names."""
        if effect.idempotency_key is not None or effect.call_id is None:
            return effect.idempotency_key
        return self.calls[effect.call_id].idempotency_key


class Index:
    """Compares fields with many records at once.

    A set of records is a whole number with one bit for each record. A request or claim is then
    compared with every effect in one step per field, not one step per effect.
    """

    def __init__(self, members: bool = False) -> None:
        """With `members`, a list has a value if it holds it: an email to two people is an email to
        each. A list that holds only some of the wanted items settles nothing."""
        self._members = members
        self._items: dict[tuple[str, str, str], int] = {}
        self._all: dict[str, int] = {}
        self._has: dict[tuple[str, str], int] = {}
        self._equal: dict[tuple[str, str, str], int] = {}

    def add(self, position: int, tool: str, fields: dict[str, Any]) -> None:
        """Adding a position again gives its fields more than one possible value."""
        bit = 1 << position
        self._all[tool] = self._all.get(tool, 0) | bit
        for name, value in fields.items():
            if value is not None:  # null says nothing, like a field that is not there
                has, equal = (tool, name), (tool, name, canonical_json(value))
                self._has[has] = self._has.get(has, 0) | bit
                self._equal[equal] = self._equal.get(equal, 0) | bit
                for text in self._each(value):
                    self._items[tool, name, text] = self._items.get((tool, name, text), 0) | bit

    def _each(self, value: Any) -> set[str]:
        if not self._members:
            return set()
        return {canonical_json(item) for item in (value if isinstance(value, list) else [value])}

    def compare(
        self, tool: str, fields: dict[str, Any], *, ignored: Iterable[str] = ()
    ) -> tuple[int, int, int]:
        """The records of the tool with every value, those with a different one, and the rest.

        The rest lack a field or have a part of it, so they cannot settle whether they fit. An ignored
        field still has to be present, but its value does not decide the match.
        """
        every = equal = self._all.get(tool, 0)
        different = 0
        ignored = set(ignored)
        for name, value in fields.items():
            if name in ignored:
                if value is not None:
                    present = self._has.get((tool, name), 0)
                    equal &= present
                    every &= self._all.get(tool, 0)
                continue
            if value is None:
                equal = 0
                continue
            matching = self._equal.get((tool, name, canonical_json(value)), 0)
            held = [self._items.get((tool, name, text), 0) for text in self._each(value)]
            some = 0
            if held:
                matching |= reduce(and_, held)
                some = reduce(or_, held) & ~matching
            equal &= matching
            different |= self._has.get((tool, name), 0) & ~matching & ~some
        unknown = every & ~equal & ~different
        return equal, different, unknown

    def of(self, tool: str) -> int:
        return self._all.get(tool, 0)


def positions(records: int) -> Iterator[int]:
    """The positions in a set from an Index, lowest first."""
    while records:
        lowest = records & -records
        yield lowest.bit_length() - 1
        records ^= lowest


def finding(check: str, parts: Sequence[Part], subject: str | None = None, met: str | None = None) -> Finding:
    """Combine the parts. `met` replaces the summary when every part is met."""
    status = min((part.status for part in parts), key=_WORST_FIRST.index)
    chosen = [part for part in parts if part.status is status]
    summary = chosen[0].summary
    if status is Status.MET and met is not None:
        summary = met
    elif len(chosen) > 1:
        summary = f"{summary.removesuffix('.')} (and {len(chosen) - 1} more)."
    return Finding(
        check,
        subject,
        status,
        CHECKS[check],
        summary,
        unique(item for part in chosen for item in part.evidence),
        tuple(dict.fromkeys(text for part in chosen for text in part.missing)),
    )


def unique(items: Iterable[Evidence]) -> tuple[Evidence, ...]:
    return tuple({(item.source, item.id, item.path): item for item in items}.values())


def same(a: Any, b: Any) -> bool:
    """Equal as JSON. Python alone would say that true equals 1."""
    return canonical_json(a) == canonical_json(b)


def show(value: Any) -> str:
    """A value from the run as short text on one line."""
    text = " ".join((value if isinstance(value, str) else canonical_json(value)).split())
    return text if len(text) <= 60 else f"{text[:57]}..."


def names(items: Sequence[str]) -> str:
    listed = [show(item) for item in items[:SHOWN]]
    if len(items) > SHOWN:
        listed.append(f"{len(items) - SHOWN} more")
    return listed[0] if len(listed) == 1 else f"{', '.join(listed[:-1])} and {listed[-1]}"


def values(fields: dict[str, Any]) -> str:
    listed = [f"{name} {show(value)}" for name, value in islice(fields.items(), SHOWN)]
    if len(fields) > SHOWN:
        listed.append(f"{len(fields) - SHOWN} more fields")
    return " and ".join(listed)


def times(count: int) -> str:
    return "once" if count == 1 else f"{count} times"


def dollars(microusd: int) -> str:
    whole, part = divmod(microusd, 1_000_000)
    return f"${whole}.{f'{part:06d}'.rstrip('0').ljust(2, '0')}"


def describe(tool: str, fields: dict[str, Any]) -> str:
    """Name an action by its identity: `create_refund for order-100 (amount_minor 5000)`."""
    if not fields:
        return tool
    (first, value), *rest = islice(fields.items(), SHOWN)
    head = show(value) if isinstance(value, str) else f"{first} {show(value)}"
    tail = ", ".join(f"{name} {show(item)}" for name, item in rest)
    if len(fields) > SHOWN:
        tail += f", {len(fields) - SHOWN} more"
    return f"{tool} for {head}" + (f" ({tail})" if tail else "")
