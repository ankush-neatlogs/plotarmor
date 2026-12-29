"""What the owner of an agent says so that `plotarmor assess FILE` can run it again and again."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from plotarmor.schema import PriceTable, Request

_ENV = "PLOTARMOR_READING"


class StartedTooEarly(BaseException):
    """The file calls a tool while it is only being read. No Exception: the file must not catch it."""


class Consent:
    """The yes of the owner of a file. Without it none of the tools that were wrapped while the file was
    read ever runs, from no thread and at no later time. `tried` says what was stopped."""

    def __init__(self, file: str) -> None:
        self.file, self.given, self.tried = file, False, list[str]()

    def stop(self, what: str) -> None:
        self.tried.append(what)
        raise StartedTooEarly(f"{what} was stopped: {self.file} is only being read, and nothing was allowed yet")


# Of the process and not a ContextVar: a thread or a pool that the file starts has a context of its own.
# A process that is started by the file is not allowed anything either.
_reading: Consent | None = Consent(os.environ[_ENV]) if _ENV in os.environ else None


@contextmanager
def reading(file: str) -> Iterator[Consent]:
    """While `plotarmor assess` reads the file. Nobody has said yes yet, so no tool runs."""
    global _reading
    before, _reading = _reading, Consent(file)
    os.environ[_ENV] = file
    try:
        yield _reading
    finally:
        _reading = before
        os.environ.pop(_ENV, None)


def being_read() -> Consent | None:
    return _reading


def must_be_allowed(consent: Consent | None, what: str) -> None:
    """`consent` is that of the file in which the Armor was made."""
    for each in (consent, _reading):
        if each is not None and not each.given:
            each.stop(what)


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
