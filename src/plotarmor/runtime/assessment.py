"""What the owner of an agent says so that `plotarmor assess FILE` can run it again and again."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Hashable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakKeyDictionary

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
        raise StartedTooEarly(f"{what} was stopped: {self.file} has allowed nothing. The whole file must be read, with test_system=True")


# Of the process and not a ContextVar: a thread or a pool that the file starts has a context of its own.
# A process that is started by the file is not allowed anything either.
_reading: Consent | None = Consent(os.environ[_ENV]) if _ENV in os.environ else None
# What outlives the reading. After a refusal both stay closed until the process ends: the functions of the
# file, for whoever calls one without its wrapper, and the threads of the file, whatever they call.
_functions: dict[Hashable, Consent] = {}
_threads: WeakKeyDictionary[threading.Thread, Consent] = WeakKeyDictionary()


@contextmanager
def reading(file: str) -> Iterator[Consent]:
    """While `plotarmor assess` reads the file. Nobody has said yes yet, so no tool runs."""
    global _reading
    before, _reading = _reading, Consent(file)
    consent, others = _reading, set(threading.enumerate())
    os.environ[_ENV] = file
    try:
        yield consent
    finally:
        _threads.update({thread: consent for thread in threading.enumerate() if thread not in others})
        _reading = before
        os.environ.pop(_ENV, None)


def being_read() -> Consent | None:
    return _reading


def belongs_to(consent: Consent | None, function: Callable[..., Any]) -> None:
    """An Armor of this file wrapped the function."""
    if consent is not None and isinstance(function, Hashable):
        _functions[function] = consent


def must_be_allowed(consent: Consent | None, what: str, function: Callable[..., Any] | None = None) -> None:
    """`consent` is that of the file in which the Armor was made. Who has no Armor gives the function."""
    owner = _functions.get(function) if isinstance(function, Hashable) else None
    for each in (consent, owner, _threads.get(threading.current_thread()), _reading):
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
