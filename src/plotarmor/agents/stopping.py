"""How `stop()` reaches a run, also while the run still starts or while another one goes on beside it."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace

from plotarmor.schema import AgentResult, ExitStatus


class Stop:
    """Belongs to one run. It is never taken back, so a stop that comes early is not forgotten."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._actions: list[Callable[[], None]] = []

    def is_set(self) -> bool:
        return self._event.is_set()

    def then(self, action: Callable[[], None]) -> None:
        """Do this when the run is stopped, or now if it already is."""
        with self._lock:
            if not self._event.is_set():
                self._actions.append(action)
                return
        action()

    def set(self) -> None:
        with self._lock:
            self._event.set()
            actions, self._actions = self._actions, []
        for action in actions:
            action()


class Runs:
    """The runs of one adapter that go on now.

    Who calls `run()` in one thread and `stop()` in another cannot know which came first. So the order
    does not matter: a stop that finds no run ends the next one, and only that one. A stop that finds runs
    ends those, and the next one starts fresh.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: set[Stop] = set()
        self._early = False  # a stop came while there was no run

    @contextmanager
    def one(self) -> Iterator[Stop]:
        """Enter it before anything else of the run happens."""
        stop = Stop()
        with self._lock:
            self._active.add(stop)
            early, self._early = self._early, False
        if early:
            stop.set()
        try:
            yield stop
        finally:
            with self._lock:
                self._active.discard(stop)

    def stop(self) -> None:
        """All of them: nobody says which one is meant."""
        with self._lock:
            active = list(self._active)
            self._early = not active
        for stop in active:
            stop.set()


def ended(result: AgentResult, finished: bool, stopped: bool) -> AgentResult:
    """An answer counts only if no call of the run is left that can still write."""
    if result.status is not ExitStatus.COMPLETED or (finished and not stopped):
        return result
    status = ExitStatus.STOPPED if stopped else ExitStatus.TIMED_OUT
    return replace(result, status=status, final_message=None)
