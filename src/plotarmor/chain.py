"""The fixed way to a tool: recorder, Shield, faults, tool.

- The recorder is outermost. The call is on record before anything else happens, and the recorded
  result is what the agent received.
- The Shield comes next, so a call that it answers never reaches the tool.
- Faults come last. A timeout after the write then hits between the Shield and the tool, as it would
  with a real network.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from typing import Any

from plotarmor.interfaces import Do, Flow, Invocation, Layer, Next, Sleep, Step
from plotarmor.schema import Plane


class Chain:
    """The order cannot be chosen, so it cannot be wrong. Only the benchmark's raw subject, which runs
    without PlotArmor, has no recorder."""

    def __init__(
        self,
        recorder: Layer | None,
        shield: Layer | None = None,
        faults: Layer | None = None,
        *,
        policy: Layer | None = None,
        before: Layer | None = None,
    ) -> None:
        self._layers = tuple(layer for layer in (recorder, policy, before, shield, faults) if layer is not None)
        if recorder is None and shield is not None:
            raise ValueError("the Shield needs a recorder: what it stops must be on record")
        self._has_faults = faults is not None

    def call(self, invocation: Invocation) -> Any:
        """Run a sync tool. Returns the tool's own object and raises its own exception."""
        self._refuse_faults_in_production(invocation)
        try:
            return self._run(0, invocation)
        except _Stopped as exc:
            raise exc.args[0] from None

    async def acall(self, invocation: Invocation) -> Any:
        """The same for an async tool, or for a sync one that an async agent calls."""
        self._refuse_faults_in_production(invocation)
        try:
            return await self._arun(0, invocation)
        except _Stopped as exc:
            # Python lets no StopIteration out of a coroutine. The layers saw the tool's own error.
            raise RuntimeError("the tool raised StopIteration") from exc.args[0]

    def _refuse_faults_in_production(self, invocation: Invocation) -> None:
        if self._has_faults and invocation.context.plane is Plane.PRODUCTION:
            raise RuntimeError("faults are for the build plane; this run is in production")

    def _run(self, depth: int, call: Invocation) -> Any:
        if depth == len(self._layers):
            return _execute(call)
        flow = self._layers[depth].handle(call)
        value: Any = None
        error: BaseException | None = None
        while True:
            try:
                step = _advance(flow, value, error)
            except StopIteration as done:
                return done.value
            value, error = None, None
            try:
                if isinstance(step, Next):
                    value = self._run(depth + 1, step.call)
                elif isinstance(step, Do):
                    value = step.function(*step.args)
                    if inspect.iscoroutine(value):
                        value.close()
                        raise TypeError("an async function needs an async tool")
                elif isinstance(step, Sleep):
                    time.sleep(step.seconds)
                else:
                    step.event.wait(step.seconds)
            except BaseException as exc:  # noqa: BLE001 - the layer decides what to do with it
                error = exc

    async def _arun(self, depth: int, call: Invocation) -> Any:
        if depth == len(self._layers):
            result = _execute(call)
            return await result if inspect.isawaitable(result) else result
        flow = self._layers[depth].handle(call)
        value: Any = None
        error: BaseException | None = None
        while True:
            try:
                step = _advance(flow, value, error)
            except StopIteration as done:
                return done.value
            value, error = None, None
            try:
                if isinstance(step, Next):
                    value = await self._arun(depth + 1, step.call)
                elif isinstance(step, Do):
                    value = step.function(*step.args)
                    if inspect.isawaitable(value):
                        value = await value
                elif isinstance(step, Sleep):
                    await asyncio.sleep(step.seconds)
                else:
                    await asyncio.to_thread(step.event.wait, step.seconds)
            except BaseException as exc:  # noqa: BLE001 - the layer decides what to do with it
                error = exc


def _advance(flow: Flow, value: Any, error: BaseException | None) -> Step:
    return flow.send(value) if error is None else flow.throw(error)


class _Stopped(Exception):
    """Carries a StopIteration of the tool past the generators, which would change its type."""

    code = "StopIteration"


def _execute(call: Invocation) -> Any:
    try:
        return call.execute()
    except StopIteration as exc:
        raise _Stopped(exc) from exc
