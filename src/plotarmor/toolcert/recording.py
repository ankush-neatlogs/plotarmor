"""Records the calls of a test and runs them so that a tool that hangs cannot hold up the test."""

from __future__ import annotations

import asyncio
import inspect
import re
import threading
import time
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, replace
from typing import Any, cast

from plotarmor.chain import Chain
from plotarmor.interfaces import Invocation, Tool
from plotarmor.runtime.layers import Recorder
from plotarmor.runtime.log import StoredRunLog
from plotarmor.schema import Body, Event, RunContext, ToolCall, ToolResult

_RETRY_FIELDS = ("retry_after_ms", "retry_after_seconds", "retry_after_s", "retry_after")
_RETRY_TEXT = re.compile(
    r"\d+(\.\d+)?\s*(ms|milliseconds?|s|secs?|seconds?|m|mins?|minutes?|h|hours?)\b", re.IGNORECASE
)


class Clock:
    """Real time, or the clock of a sandbox next to it. A call that hangs takes real time."""

    def __init__(self, now_ms: Callable[[], int] | None, wait_ms: Callable[[int], None] | None) -> None:
        self._now_ms, self._wait_ms = now_ms, wait_ms

    def now_ms(self) -> int:
        return self._now_ms() if self._now_ms else time.monotonic_ns() // 1_000_000

    def start(self) -> Callable[[], int]:
        """Returns a function that says how many milliseconds have passed since."""
        real, virtual = time.perf_counter_ns(), self._now_ms() if self._now_ms else 0

        def passed() -> int:
            elapsed = (time.perf_counter_ns() - real) // 1_000_000
            return max(elapsed, self._now_ms() - virtual) if self._now_ms else elapsed

        return passed

    def wait(self, ms: int) -> None:
        if ms > 0:
            (self._wait_ms or (lambda n: time.sleep(n / 1000)))(ms)


class Log:
    """The events of one test, in memory. After `close`, a call that still hangs can add nothing.

    It corrects the duration of a call when the sandbox has a clock of its own.
    """

    def __init__(self, context: RunContext, clock: Clock) -> None:
        self.context = context
        self.events: list[Event] = []
        self.lost = 0
        self._clock = clock
        self._running: dict[str, Callable[[], int]] = {}
        self._lock = threading.Lock()
        self._closed = False

    def record(self, body: Body) -> bool:
        if isinstance(body, ToolCall):
            self._running[body.call_id] = self._clock.start()
        elif isinstance(body, ToolResult):
            body = replace(body, duration_ms=self._running[body.call_id]())
        with self._lock:
            if self._closed:
                return False
            c, seq, at_ms = self.context, len(self.events) + 1, time.time_ns() // 1_000_000
            self.events.append(Event(c.org_id, c.project_id, c.run_id, seq, at_ms, body))
            return True

    def lose(self, why: BaseException | str) -> None:
        self.lost += 1

    def close(self) -> None:
        with self._lock:
            self._closed = True


def retry_hint(error: BaseException | None) -> Any:
    """The waiting time that an error gives: in a field, or as a number with a unit in its text."""
    if error is None:
        return None
    for name in _RETRY_FIELDS:
        value = getattr(error, name, None)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            return {name: value}
    found = _RETRY_TEXT.search(str(error))
    return found.group(0) if found else None


@dataclass(slots=True)
class Answer:
    """How a call ended, with the tool's own objects. They are never stored."""

    ended: bool = False
    result: Any = None
    error: BaseException | None = None


class Caller:
    """Calls the tool through the chain, each time on a thread of its own, and waits only so long."""

    def __init__(self, tool: Tool, log: Log) -> None:
        self._tool, self._context = tool, log.context
        self._chain = Chain(Recorder(cast(StoredRunLog, log)))  # it needs only `record` and `lose`
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def call(
        self, calls: Mapping[str, dict[str, Any]], function: Callable[..., Any], patience_ms: int
    ) -> dict[str, Answer]:
        """Make all `calls` (id -> arguments) at once."""
        answers = {call_id: Answer() for call_id in calls}
        threads = [
            threading.Thread(target=self._one, args=(i, calls[i], function, answers[i]), daemon=True)
            for i in calls
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + patience_ms / 1000
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        return answers

    def _one(
        self, call_id: str, arguments: dict[str, Any], function: Callable[..., Any], answer: Answer
    ) -> None:
        def execute() -> Any:
            return function(**arguments)

        invocation = Invocation(self._context, self._tool, call_id, arguments, execute)
        try:
            if inspect.iscoroutinefunction(function):
                answer.result = self._run(self._chain.acall(invocation))
            else:
                answer.result = self._chain.call(invocation)
        except BaseException as error:  # noqa: BLE001 - whatever the tool raises is what we came for
            answer.error = error
        answer.ended = True

    def ask(self, function: Callable[..., Any], *args: Any, patience_ms: int = 60_000) -> Any:
        """Call a hook of the owner. Raises what it raises, or TimeoutError."""
        answer = Answer()

        def run() -> None:
            try:
                value = function(*args)
                answer.result = self._run(value) if inspect.iscoroutine(value) else value
            except BaseException as error:  # noqa: BLE001 - raised again below
                answer.error = error
            answer.ended = True

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(patience_ms / 1000)
        if not answer.ended:
            raise TimeoutError(f"it did not answer within {patience_ms} ms")
        if answer.error is not None:
            raise answer.error
        return answer.result

    def _run(self, work: Coroutine[Any, Any, Any]) -> Any:
        """All async work shares one event loop, because a client often belongs to the loop it met first."""
        with self._lock:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
                self._thread.start()
        return asyncio.run_coroutine_threadsafe(work, self._loop).result()

    def close(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join()
            self._loop.close()
