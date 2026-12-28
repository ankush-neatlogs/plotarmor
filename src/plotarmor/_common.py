"""Helpers shared by the check modules: lookups, evidence, plain wording and status order."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, cast

from plotarmor.contract import (
    CHECKS,
    Evidence,
    Finding,
    Run,
    SideEffect,
    Source,
    Status,
    canonical_json,
    cite,
)

# When several records are involved, the check takes the first of these that occurs.
_WORST_FIRST = (Status.NOT_MET, Status.INCONCLUSIVE, Status.NOT_ASSESSED, Status.MET)

# To show that a record is absent, cite this many of the records that are there. Citing all of
# them for every absent one would make the result grow with the square of the run.
SHOWN = 10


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
        self._plain = run.to_dict()
        self.tools = {tool.name: tool for tool in run.tools}
        self.effects = {effect.id: effect for effect in run.effects or ()}
        self._written = (
            {tool.name for tool in run.tools if tool.side_effect is SideEffect.WRITE}
            | set(run.policy.identity_fields)
            | {effect.tool for effect in run.effects or ()}
        )

    def to_dict(self) -> dict[str, Any]:
        return self._plain

    def cite(self, source: Source, id: str | None, *paths: str) -> tuple[Evidence, ...]:
        # cite() only needs to_dict(). Passing the stored copy avoids converting the whole run
        # again for each piece of evidence, which is very slow for a large run.
        return tuple(cite(cast(Run, self), source, id, path) for path in paths)

    def writes(self, tool: str) -> bool:
        """Whether anything recorded says the tool writes, even if its contract says it reads."""
        return tool in self._written


def finding(
    check: str, parts: Sequence[Part], subject: str | None = None, met: str | None = None
) -> Finding:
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
    if type(a) is not type(b):
        return False
    return canonical_json(a) == canonical_json(b) if isinstance(a, (dict, list)) else a == b


def show(value: Any) -> str:
    """A value from the run as short text on one line."""
    text = " ".join((value if isinstance(value, str) else canonical_json(value)).split())
    return text if len(text) <= 60 else f"{text[:57]}..."


def names(items: Iterable[str]) -> str:
    listed = [show(item) for item in items]
    return listed[0] if len(listed) == 1 else f"{', '.join(listed[:-1])} and {listed[-1]}"


def times(count: int) -> str:
    return "once" if count == 1 else f"{count} times"


def dollars(microusd: int) -> str:
    whole, part = divmod(microusd, 1_000_000)
    return f"${whole}.{f'{part:06d}'.rstrip('0').ljust(2, '0')}"


def describe(tool: str, fields: dict[str, Any]) -> str:
    """Name an action by its identity: `create_refund for order-100 (amount_minor 5000)`."""
    if not fields:
        return tool
    (first, value), *rest = fields.items()
    head = show(value) if isinstance(value, str) else f"{first} {show(value)}"
    tail = ", ".join(f"{name} {show(item)}" for name, item in rest)
    return f"{tool} for {head}" + (f" ({tail})" if tail else "")
