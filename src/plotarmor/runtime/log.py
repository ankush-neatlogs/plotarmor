"""The one writer of a run's events."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable

from plotarmor.interfaces import EventStore
from plotarmor.runtime.patience import Job, Overdue, Patience
from plotarmor.schema import (
    Body,
    ContractError,
    Event,
    FaultSpec,
    RunContext,
    RunEnded,
    RunOutcome,
    RunStarted,
    ToolDef,
    ToolResult,
)

logger = logging.getLogger("plotarmor")


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _next_millisecond() -> None:
    """Wait for it, because an event says the true time. A clock that stands still or was set back holds nobody
    up for longer than a few milliseconds."""
    now, stop = _now_ms(), time.monotonic() + 0.005
    while _now_ms() <= now and time.monotonic() < stop:
        time.sleep(0.0002)


class StoredRunLog:
    """Numbers the events of one run and stores each before `record` returns.

    An event that cannot be stored is dropped and counted, and the next one takes its number, so the
    stored numbers have no gap. A store that raises may still have stored the event. The log finds
    that out when the next event is refused because its number is taken.
    """

    def __init__(
        self, store: EventStore, patience: Patience, context: RunContext, tools: tuple[ToolDef, ...]
    ) -> None:
        self._store = store
        self._patience = patience
        self._context = context
        self._start = self._event(1, RunStarted(context, tools))
        self._lock = threading.Lock()
        self._seq = 0
        self._lost = 0
        self._doubt: Event | None = None  # it failed, and may be stored all the same
        self._late: Job | None = None  # the call that is still storing `_doubt`
        self._tried = False  # to store the start
        self._taken = False  # the run id belongs to another run
        self._warned = False
        self._left: frozenset[str] = frozenset()  # calls that had not ended when the run did

    @property
    def patience(self) -> float:
        return self._patience.seconds

    @property
    def lost_events(self) -> int:
        """Events that are not known to be stored."""
        with self._lock:
            return self._lost

    def start(self) -> bool:
        """Store `run_started`. If that fails, it is tried again before the next event."""
        with self._lock:
            return self._started()

    def record(self, body: Body) -> bool:
        with self._lock:
            if isinstance(body, ToolResult) and body.call_id in self._left:
                return False
            return self._record(body)

    def end(
        self,
        outcome: RunOutcome,
        reason: str = "",
        unfired: tuple[FaultSpec, ...] = (),
        left: Iterable[str] = (),
    ) -> bool:
        """`left` are calls that a planned fault held until now. They never ended during the run, so
        what they give later is not recorded."""
        with self._lock:
            self._left = frozenset(left)
            self._settle()
            if self._doubt is not None and self._stored(self._doubt):
                self._found_doubt()
            done = self._record(RunEnded(outcome, self._lost, reason, unfired_faults=unfired))
        if self._context.parent_run_id is not None:
            _next_millisecond()  # so that what the caller does next is later than all of this run
        return done

    def lose(self, why: BaseException | str) -> None:
        """Count an event that could not even be made."""
        with self._lock:
            self._drop(why)

    # Everything below runs with the lock held.

    def _record(self, body: Body) -> bool:
        if self._started():
            for _ in range(2):  # the second time, if the first one shows that `_doubt` was stored
                stored = self._append(body)
                if stored is not None:
                    return stored
        self._drop("the run could not be started" if not self._seq else "its number is taken")
        return False

    def _started(self) -> bool:
        if self._seq == 0 and not self._taken:
            try:
                self._call(self._start)
                self._seq = 1
            except ContractError:
                # Event 1 is there. It is ours if an earlier try failed after storing it.
                self._taken = not (self._tried and self._stored(self._start))
                self._seq = 0 if self._taken else 1
                if self._taken:
                    self._warn(f"another run already has the id {self._context.run_id!r}")
            except Exception as exc:  # noqa: BLE001 - whatever the store raises, the agent goes on
                self._warn(exc)
            finally:
                self._tried = True
        return self._seq > 0

    def _append(self, body: Body) -> bool | None:
        """True: stored. False: dropped and counted. None: try once more."""
        self._settle()
        event = self._event(self._seq + 1, body)
        try:
            self._call(event)
        except ContractError as exc:
            if self._doubt is not None and self._stored(self._doubt):
                self._found_doubt()
                return None
            self._drop(exc)
            return False
        except Overdue as exc:
            if exc.job is not None:
                self._doubt, self._late = event, exc.job
            self._drop(exc)
            return False
        except Exception as exc:  # noqa: BLE001 - see above
            self._doubt = event
            self._drop(exc)
            return False
        except BaseException:  # such as Ctrl-C while waiting
            self._doubt = event
            self._lost += 1
            raise
        self._seq += 1
        self._doubt = None
        return True

    def _settle(self) -> None:
        """Look at a call that was overdue. It may have ended well in the meantime."""
        if self._late is not None and self._late.done.is_set():
            if self._late.error is None:
                self._found_doubt()
            self._late = None

    def _found_doubt(self) -> None:
        self._seq += 1
        self._lost -= 1
        self._doubt = self._late = None

    def _call(self, event: Event) -> None:
        self._patience.call(self._store.append, event)

    def _stored(self, event: Event) -> bool:
        c = self._context
        try:
            page = self._patience.call(self._store.read, c.org_id, c.project_id, c.run_id, event.seq - 1)
            return bool(page) and page[0] == event
        except Exception:  # noqa: BLE001 - see above
            return False

    def _event(self, seq: int, body: Body) -> Event:
        c = self._context
        return Event(c.org_id, c.project_id, c.run_id, seq, _now_ms(), body)

    def _drop(self, why: BaseException | str) -> None:
        self._lost += 1
        self._warn(why)

    def _warn(self, why: BaseException | str) -> None:
        """Once for each run. The text of an error may hold data, so only its kind is logged."""
        if not self._warned:
            self._warned = True
            what = why if isinstance(why, str) else type(why).__name__
            logger.warning("PlotArmor could not record an event of run %s: %s", self._context.run_id, what)
