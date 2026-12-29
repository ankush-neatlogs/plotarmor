"""What the owner of an agent says so that `plotarmor assess FILE` can run it again and again."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from plotarmor.schema import PriceTable, Request

# Set while `plotarmor assess` reads a file. Nobody has said yes yet, so no tool may be called.
reading_file: ContextVar[str | None] = ContextVar("plotarmor_reading_file", default=None)


class StartedTooEarly(BaseException):
    """The file calls a tool while it is only being read. No Exception: the file must not catch it."""


def not_while_reading(what: str) -> None:
    file = reading_file.get()
    if file is not None:
        raise StartedTooEarly(
            f"{file} {what} while it is being read, before anything was allowed. Put the lines that start your "
            'agent at the end of the file, under:  if __name__ == "__main__":'
        )


@dataclass(frozen=True, slots=True)
class OwnAssessment:
    """See `Armor.assessment`. What is None was not said."""

    agent: Callable[..., Any]
    asked: tuple[Request, ...] | None
    fresh: Callable[[], Any] | None
    test_system: bool
    state: Callable[[], Any] | None = None
    says: Mapping[str, str | Sequence[str]] = field(default_factory=dict)
    max_cost_usd: float | None = None
    tool_cost_usd: float | Mapping[str, float] | None = None
    prices: PriceTable | None = None
    max_tool_calls: int = 20
    tool_tests: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
