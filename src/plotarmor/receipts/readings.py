"""Finds records that two readings of the target system disagree about.

A `Run` holds one reading. If an earlier or later one says something else, nobody knows which is
right, so the record proves nothing and contradicts nothing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from plotarmor.contract import Call, Effect, Run
from plotarmor.schema import EffectsRead, Event, sha256_of

_NAME = re.compile(r"[A-Za-z0-9_-]+")  # the names that the referee can cite


@dataclass(frozen=True, slots=True)
class Clash:
    """`places` are the two events and the paths in them that disagree."""

    tool: str
    text: str
    call_ids: frozenset[str]
    places: tuple[tuple[Event, str], ...]


@dataclass(frozen=True, slots=True)
class _Seen:
    event: Event
    path: str
    effect: Effect


def find_clashes(run: Run, events: Iterable[Event]) -> tuple[Run, dict[str, Clash]]:
    """The run with every such record in a form that settles nothing, and the clashes by effect id.

    If one of the readings also disagrees with the call that made the record, the run gets that one:
    the referee then reports the conflict itself. Otherwise the values in doubt are left out.
    """
    seen: dict[tuple[str, str], list[_Seen]] = {}
    gone: dict[tuple[str, str], Event] = {}
    for event in events:
        if not isinstance(event.body, EffectsRead) or event.run_id != run.run_id:
            continue
        now = {(effect.tool, effect.id) for effect in event.body.effects}
        for key in seen.keys() - now:
            if key[0] in event.body.tools:
                gone.setdefault(key, event)
        for i, effect in enumerate(event.body.effects):
            seen.setdefault((effect.tool, effect.id), []).append(_Seen(event, f"body.effects.{i}", effect))
    if run.effects is None:
        return run, {}

    effects = {effect.id: effect for effect in run.effects}
    clashes: dict[str, Clash] = {}
    for (tool, id), readings in seen.items():
        changed = _changed(readings)
        if not changed and (tool, id) not in gone:
            continue
        latest = effects.get(id, readings[-1].effect)
        calls = [c for c in run.calls if c.id == latest.call_id or (c.result or {}).get("effect_id") == id]
        call_ids = frozenset(call.id for call in calls)
        if (tool, id) in gone:
            text = f"{id} was read back once, and was gone in a later reading."
            last = readings[-1]
            places = ((last.event, f"{last.path}.id"), (gone[tool, id], "body.effects"))
            clashes[id] = Clash(tool, text, call_ids, places)
            if any((call.result or {}).get("effect_id") == id for call in calls):
                effects.pop(id, None)  # the referee reports that the call says otherwise
            else:
                effects[id] = _usable(run, replace(latest, fields={}))
            continue
        name, (first, later) = next(iter(changed.items()))
        before, after = (item.effect.fields[name] for item in (first, later))
        text = f"{id} was read back with {name} {before}, and later with {after}."
        paths = [f"{item.path}.fields.{name}" for item in (first, later)]
        places = ((first.event, paths[0]), (later.event, paths[1]))
        clashes[id] = Clash(tool, text, call_ids, places)
        other = next((r.effect for r in reversed(readings) if _denies(r.effect, calls, changed)), None)
        if other is None:
            other = replace(latest, fields={k: v for k, v in latest.fields.items() if k not in changed})
        effects[id] = _usable(run, other)
    return (replace(run, effects=tuple(effects.values())) if clashes else run), clashes


def _changed(readings: list[_Seen]) -> dict[str, tuple[_Seen, _Seen]]:
    """The fields with two values, and the readings that hold them. Null is no value."""
    first: dict[str, _Seen] = {}
    out: dict[str, tuple[_Seen, _Seen]] = {}
    for reading in readings:
        for name, value in reading.effect.fields.items():
            if value is None:
                continue
            before = first.setdefault(name, reading)
            if sha256_of(before.effect.fields[name]) != sha256_of(value):
                out.setdefault(name, (before, reading))
    return out


def _denies(effect: Effect, calls: Iterable[Call], names: Iterable[str]) -> bool:
    """Whether the effect has another value in one of the fields than a call that made it."""
    sent: list[Mapping[str, Any]] = [part for c in calls for part in (c.arguments, c.result or {})]
    return any(
        name in part and name in effect.fields and sha256_of(part[name]) != sha256_of(effect.fields[name])
        for part in sent
        for name in names
    )


def _usable(run: Run, effect: Effect) -> Effect:
    """As `to_run` would put it into a run."""
    known = any(call.id == effect.call_id for call in run.calls)
    fields = {name: value for name, value in effect.fields.items() if _NAME.fullmatch(name)}
    return replace(effect, call_id=effect.call_id if known else None, fields=fields)
