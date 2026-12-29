"""What the owner says about a test: the tool, the test system, examples, and hooks into that system."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from plotarmor.interfaces import Tool
from plotarmor.schema import Record, SideEffectKind
from plotarmor.schema.jsonschema import mismatches

ENVIRONMENTS = ("sandbox", "test")
AUTH_CASES = ("missing", "wrong", "expired")
NO_PERMISSION = "no_permission"

Arguments = Mapping[str, Any]
State = Mapping[str, Sequence[Mapping[str, Any]]]


class NotATestSystem(ValueError):
    """ToolCert writes on purpose, so it runs only where the caller says that this is fine."""


@dataclass(frozen=True, slots=True)
class Policy(Record):
    """What a tool may be, set by the owner of the agent and not by the author of the tool.

    A tool that asks for a permission or has a side effect which is not in here is refused. An empty
    list allows nothing.
    """

    side_effects: tuple[SideEffectKind, ...]
    permissions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolTest:
    """One tool and how to test it. Everything after `environment` is optional, and what is left out
    leaves its checks `not_assessed`.

    `environment` is "sandbox" or "test". Nobody else may use the test system during the test.

    `examples` are arguments of calls that work. Give two that act on different things. `failures`
    maps an error code to arguments that must fail with it. ToolCert fills in `key_argument` itself.

    `state` returns the records of the test system by collection, each with an `id`, like
    `ToolPack.state()`. It shows every write, also one that `read_back` does not list. Leave out what
    changes by itself.

    The next hooks are functions with the arguments of the tool. Each is the same tool in another
    situation. `auth` has it with other credentials: `missing`, `wrong`, `expired`, and if you like
    `no_permission`. `rate_limited` is over its limit. `slow` works against a system that answers
    too late.

    `all_items` takes the arguments of an example and returns all items of the list, in order.

    `key_lasts_ms` is the key lifetime from the first call. The test waits only for the time that remains.
    If the clock misses the deadline, the check stays open.

    `now_ms` and `wait_ms` are the clock of a sandbox that has its own.

    `max_effects` stops the test before a call that could write more than that.
    """

    tool: Tool
    environment: str
    examples: Sequence[Arguments] = ()
    failures: Mapping[str, Arguments] = field(default_factory=dict)
    state: Callable[[], State] | None = None
    policy: Policy | None = None
    auth: Mapping[str, Callable[..., Any]] = field(default_factory=dict)
    rate_limited: Callable[..., Any] | None = None
    slow: Callable[..., Any] | None = None
    all_items: Callable[[Arguments], Sequence[Any]] | None = None
    key_lasts_ms: int | None = None
    now_ms: Callable[[], int] | None = None
    wait_ms: Callable[[int], None] | None = None
    max_effects: int = 10

    def __post_init__(self) -> None:
        name = self.tool.definition.name
        if self.environment not in ENVIRONMENTS:
            raise NotATestSystem(
                f"{name}: ToolCert writes on purpose, so it runs only against a sandbox or a test account. "
                f'Set environment="sandbox" or "test" if this is one. It is {self.environment!r}'
            )
        if (self.now_ms is None) != (self.wait_ms is None):
            raise ValueError(f"{name}: give now_ms and wait_ms together, or neither")
        if self.max_effects < 1:
            raise ValueError(f"{name}: max_effects must be 1 or more")
        unknown = set(self.auth) - {*AUTH_CASES, NO_PERMISSION}
        if unknown:
            raise ValueError(f"{name}: auth has no case {', '.join(sorted(unknown))}")
        for i, example in enumerate(self.examples, 1):
            problems = mismatches(self.tool.definition.input_schema, dict(example), "it")
            if problems:
                raise ValueError(f"{name}: example {i} does not fit the input schema: {'; '.join(problems)}")
