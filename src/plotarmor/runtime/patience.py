"""Calls to a store that may block, with an end to the waiting.

A store on a dead disk or network can hang for ever, and then the agent would hang with it. So a
store is called on another thread, and nobody waits longer than `seconds` for it. While a call is
overdue, later ones fail at once: a broken store costs the agent one wait, not one for each call.
"""

from __future__ import annotations

import contextvars
import os
import threading
from collections.abc import Callable, Sequence
from queue import SimpleQueue
from typing import Any

from plotarmor.interfaces import ActionStore
from plotarmor.schema import ActionRecord, ActionState, Attempt, Claim, ConfirmedBy, ExternalAction, Payload


class Overdue(TimeoutError):
    """The store did not answer in time. `job` is the call, which may still end."""

    def __init__(self, message: str, job: Job | None = None) -> None:
        super().__init__(message)
        self.job = job


class Job:
    """One call on a worker thread."""

    __slots__ = ("_context", "_function", "done", "error", "value")

    def __init__(self, function: Callable[[], Any]) -> None:
        self._function = function
        self._context = contextvars.copy_context()
        self.done = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.value = self._context.run(self._function)
        except BaseException as exc:  # noqa: BLE001 - the caller gets it
            self.error = exc


class _Workers:
    """Daemon threads that are used again. The pool of the standard library keeps the program from
    ending while a thread hangs, which is the case that this module is for."""

    def __init__(self) -> None:
        self._idle: list[SimpleQueue[Job]] = []
        self._pid = os.getpid()

    def submit(self, function: Callable[[], Any]) -> Job:
        if self._pid != os.getpid():  # threads do not survive a fork
            self._idle, self._pid = [], os.getpid()
        job = Job(function)
        try:
            queue = self._idle.pop()
        except IndexError:
            queue = SimpleQueue()
            threading.Thread(target=self._work, args=(queue,), name="plotarmor-store", daemon=True).start()
        queue.put(job)
        return job

    def _work(self, queue: SimpleQueue[Job]) -> None:
        while True:
            job = queue.get()
            job.run()
            self._idle.append(queue)  # first, so that the caller's next job finds this thread
            job.done.set()
            del job


_workers = _Workers()


def submit(function: Callable[[], Any]) -> Job:
    """Run a function on another thread."""
    return _workers.submit(function)


class Patience:
    """Waits for the calls to one store. All runs that use the store share it."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._overdue: Job | None = None

    def call(self, function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        late = self._overdue
        if late is not None:
            if not late.done.is_set():
                raise Overdue("the store is still busy with an earlier call")
            self._overdue = None
        job = submit(lambda: function(*args, **kwargs))
        if not job.done.wait(self.seconds):
            self._overdue = job
            raise Overdue(f"the store did not answer within {self.seconds:g} seconds", job)
        if job.error is not None:
            raise job.error
        return job.value


class PatientActions:
    """An ActionStore that raises when the store behind it does not answer in time."""

    def __init__(self, store: ActionStore, seconds: float) -> None:
        self._store = store
        self._patience = Patience(seconds)

    def claim(self, action: ExternalAction, attempt: Attempt, now_ms: int) -> Claim:
        return self._patience.call(self._store.claim, action, attempt, now_ms)

    def retry(self, record: ActionRecord, attempt: Attempt, now_ms: int) -> ActionRecord | None:
        return self._patience.call(self._store.retry, record, attempt, now_ms)

    def finish(
        self,
        record: ActionRecord,
        state: ActionState,
        now_ms: int,
        *,
        settles_at_ms: int | None = None,
        effect_id: str | None = None,
        extra_effect_ids: tuple[str, ...] = (),
        result: Payload | None = None,
        confirmed_by: ConfirmedBy | None = None,
    ) -> bool:
        return self._patience.call(
            self._store.finish,
            record,
            state,
            now_ms,
            settles_at_ms=settles_at_ms,
            effect_id=effect_id,
            extra_effect_ids=extra_effect_ids,
            result=result,
            confirmed_by=confirmed_by,
        )

    def find(self, org_id: str, project_id: str, action_key: str) -> Sequence[ActionRecord]:
        return self._patience.call(self._store.find, org_id, project_id, action_key)
