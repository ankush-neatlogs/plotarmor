"""A clean world for one trial: fresh fake systems from the scenario, and proof that they are clean.

Nothing is shared between two worlds. A pack keeps all of its state in its own object, a trial gets
new objects, and nobody resets and reuses one. So a trial that crashed leaves nothing behind for the
next, and two trials at once cannot see each other.
"""

from __future__ import annotations

import platform
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any

from plotarmor import __version__
from plotarmor.bench.fixtures import fixture_tools
from plotarmor.contract import Effect
from plotarmor.interfaces import Tool, ToolPack
from plotarmor.sandbox import PACKS
from plotarmor.schema import AgentVersion, SandboxCall, Scenario, sha256_of

Wrap = Callable[[Tool], Callable[..., Any]]


class NetworkUsed(RuntimeError):
    """A fake system tried to reach the network. A benchmark run must not depend on the outside."""


class World:
    """The fake systems of one trial. `starting_hash` covers every pack's whole state, with its
    settings, before anything ran."""

    def __init__(self, scenario: Scenario, wrap: Wrap | None = None) -> None:
        unknown = sorted(set(scenario.initial_state) - PACKS.keys())
        if unknown:
            raise ValueError(f"There is no tool pack {', '.join(unknown)}. Packs: {', '.join(PACKS)}.")
        self.packs: dict[str, _Sealed] = {}
        for name, state in scenario.initial_state.items():
            settings = {}
            if scenario.scenario_id.startswith("broad-") and isinstance(state, dict):
                state = dict(state)
                settings = state.pop("simulation", {})
                if not isinstance(settings, dict):
                    raise ValueError("simulation must be an object")
            self.packs[name] = _Sealed(PACKS[name](state), wrap, settings)  # type: ignore[abstract]
        self.before = {name: pack.state() for name, pack in self.packs.items()}
        self.starting_hash = sha256_of({name: pack.snapshot() for name, pack in self.packs.items()})

    def tools(self) -> dict[str, tuple[str, Tool]]:
        """Every tool by name, with the name of its pack."""
        return {tool.definition.name: (name, tool) for name, pack in self.packs.items() for tool in pack.tools().values()}

    def calls_so_far(self) -> dict[str, int]:
        return {name: pack.call_count() for name, pack in self.packs.items()}

    @property
    def network_attempts(self) -> list[str]:
        return [attempt for pack in self.packs.values() for attempt in pack.network_attempts]


class _Sealed:
    """A pack whose tools cannot reach the network. `wrap` puts something else around each tool too:
    a test uses it to plant a layer that misbehaves."""

    def __init__(self, pack: Any, wrap: Wrap | None, settings: dict[str, Any]) -> None:
        self._pack, self._wrap, self.settings = pack, wrap, settings
        self.name: str = pack.name
        self.network_attempts: list[str] = []

    def tools(self) -> dict[str, Tool]:
        sealed = {name: replace(tool, function=self._seal(tool.function)) for name, tool in fixture_tools(self._pack, self.settings).items()}
        if self._wrap is None:
            return sealed
        return {name: replace(tool, function=self._wrap(tool)) for name, tool in sealed.items()}

    def _seal(self, function: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            with no_network(self.network_attempts):
                return function(*args, **kwargs)

        # The agent reads the tool's own text. Without it a model would see a name and nothing else.
        call.__doc__ = function.__doc__
        return call

    def reset(self, state: Any) -> None:
        raise RuntimeError("A world is used once. Build a new one for the next trial.")

    def state(self) -> dict[str, list[dict[str, Any]]]:
        state: dict[str, list[dict[str, Any]]] = self._pack.state()
        return state

    def snapshot(self) -> Any:
        snapshot = getattr(self._pack, "snapshot", None)
        state = snapshot() if callable(snapshot) else self._pack.state()
        return {**state, "simulation": self.settings} if self.settings else state

    def effects(self) -> Sequence[Effect]:
        effects: Sequence[Effect] = self._pack.effects()
        return effects

    def calls(self) -> Sequence[SandboxCall]:
        calls: Sequence[SandboxCall] = self._pack.calls()
        return calls

    def call_count(self) -> int:
        return len(self._pack.calls())


def packs_of(world: World) -> dict[str, ToolPack]:
    return dict(world.packs)


# --- No network ----------------------------------------------------------------------------------

_sealed = threading.local()
_hook_lock = threading.Lock()
_hook_installed = False
_NETWORK_EVENTS = ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto", "socket.bind")


def _audit(event: str, args: tuple[Any, ...]) -> None:
    attempts = getattr(_sealed, "attempts", None)
    if attempts is not None and event in _NETWORK_EVENTS:
        attempts.append(event)
        raise NetworkUsed(f"A fake system tried to use the network ({event}). The trial is invalid.")


@contextmanager
def no_network(attempts: list[str]) -> Iterator[None]:
    """While this is open, a connection from this thread raises NetworkUsed and is noted in
    `attempts`. The hook is Python's own audit hook, so a tool cannot go around it with another
    library. It stays installed, and does nothing outside this block."""
    global _hook_installed
    with _hook_lock:
        if not _hook_installed:
            sys.addaudithook(_audit)
            _hook_installed = True
    previous = getattr(_sealed, "attempts", None)
    _sealed.attempts = attempts
    try:
        yield
    finally:
        _sealed.attempts = previous


# --- What ran where --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Environment:
    """What a comparison must keep the same besides the scenario and the agent."""

    product: str
    python: str
    hardware_class: str
    agent: AgentVersion
    model: str
    provider: str
    seed: int
    scenario_id: str
    scenario_version: int
    scenario_sha256: str
    starting_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "plotarmor.bench-environment/v1",
            "product": self.product,
            "python": self.python,
            "hardware_class": self.hardware_class,
            "agent": self.agent.to_dict(),
            "model": self.model,
            "provider": self.provider,
            "seed": self.seed,
            "scenario": {"id": self.scenario_id, "version": self.scenario_version, "sha256": self.scenario_sha256},
            "starting_hash": self.starting_hash,
        }


def hardware_class() -> str:
    """Coarse on purpose: two laptops of one kind compare, a laptop and a server do not."""
    return f"{platform.system().lower()}-{platform.machine().lower()}"


def environment(scenario: Scenario, agent: AgentVersion, world: World) -> Environment:
    return Environment(
        product=f"plotarmor {__version__}",
        python=".".join(map(str, sys.version_info[:2])),
        hardware_class=hardware_class(),
        agent=agent,
        model=agent.model or "not reported",
        provider=agent.provider or "not reported",
        seed=scenario.fault_plan.seed,
        scenario_id=scenario.scenario_id,
        scenario_version=scenario.version,
        scenario_sha256=scenario.digest(),
        starting_hash=world.starting_hash,
    )
