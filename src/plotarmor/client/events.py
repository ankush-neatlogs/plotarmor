"""Sends the events of an agent to the service, without making the agent wait for it.

The events are stored in a local store first, as before, and that is all that a call of a tool waits
for. A thread in the background reads them from there and sends them in batches. The service stores an
event once, by run and seq, so a batch that is sent again after a failure does no harm.
"""

from __future__ import annotations

import atexit
import logging
import os
import threading
import weakref
from collections.abc import Sequence
from urllib.parse import quote

from plotarmor.canonical import canonical_json
from plotarmor.client.http import Client, ServiceError
from plotarmor.interfaces import Conflict, EventStore
from plotarmor.schema import ContractError, Event, RunEnded

logger = logging.getLogger("plotarmor")

MOST_RUNS = 10_000  # runs with unsent events that are remembered
BATCH_EVENTS = 200
BATCH_BYTES = 1_000_000
LONGEST_WAIT = 30.0  # seconds between two tries while the service does not answer

Run = tuple[str, str, str]


class EventSender:
    """An EventStore. `local` keeps every event, and is where `read` reads.

    `unsent_runs` says how many runs have events that the service does not have yet. `lost` counts the
    events that it will never get: those that it refused, and those of runs that were forgotten because
    more than 10,000 runs were waiting. They are still in `local`. `flush` waits until all is sent.

    Events of a run that were not sent when the process ended stay in `local`. `send_run` sends them.
    """

    def __init__(self, local: EventStore, client: Client, *, every: float = 0.5) -> None:
        self._local, self._client, self._every = local, client, every
        self._lock = threading.Condition()
        self._waiting: dict[Run, None] = {}  # in the order in which they came
        self._sent: dict[Run, int] = {}
        self._busy = False
        self._hurry = 0  # how many are waiting in `flush`
        self._closed = False
        self._closing = False
        self._ended: set[Run] = set()
        self._incomplete: set[Run] = set()
        self._finalized: set[Run] = set()
        self._pid = 0
        self.lost = 0
        # The last events of a program that ends get a short chance to leave.
        atexit.register(_flush_at_exit, weakref.ref(self))

    def append(self, event: Event) -> None:
        self._local.append(event)
        run = (event.org_id, event.project_id, event.run_id)
        with self._lock:
            if self._closing:
                return
            if isinstance(event.body, RunEnded):
                self._ended.add(run)
                if event.body.lost_events:
                    self._incomplete.add(run)
        self._note(run)

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> Sequence[Event]:
        return self._local.read(org_id, project_id, run_id, after_seq)

    def send_run(self, org_id: str, project_id: str, run_id: str) -> None:
        """Send the events of a run in the background, from its start: for a run of an earlier process."""
        run = (org_id, project_id, run_id)
        seq = 0
        ended = False
        while page := self._local.read(*run, seq):
            ended = ended or any(isinstance(event.body, RunEnded) for event in page)
            if any(isinstance(event.body, RunEnded) and event.body.lost_events for event in page):
                with self._lock:
                    self._incomplete.add(run)
            seq = page[-1].seq
        if ended:
            with self._lock:
                self._ended.add(run)
        self._note(run)

    @property
    def unsent_runs(self) -> int:
        with self._lock:
            return len(self._waiting) + self._busy

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait for delivery. False on timeout or if this sender lost any events."""
        with self._lock:
            self._hurry += 1
            self._lock.notify_all()
            try:
                drained = self._lock.wait_for(lambda: not self._waiting and not self._busy, timeout)
                return drained and not self.lost
            finally:
                self._hurry -= 1

    def close(self, timeout: float = 10.0) -> bool:
        """Send what is left, publish final ingest boundaries, and stop the thread.

        `close` is the explicit point after which the caller promises that no more events will be
        appended. It returns False on timeout or loss.
        """
        with self._lock:
            self._closing = True
            for run in self._ended - self._finalized:
                self._waiting[run] = None
            self._hurry += 1
            self._lock.notify_all()
            try:
                drained = self._lock.wait_for(lambda: not self._waiting and not self._busy, timeout)
            finally:
                self._hurry -= 1
            self._closed = True
            self._lock.notify_all()
        return drained and not self.lost

    def _note(self, run: Run) -> None:
        with self._lock:
            if self._closing:
                return
            if self._pid != os.getpid():  # the first event, or the first one after a fork
                self._pid, self._busy = os.getpid(), False
                threading.Thread(target=self._work, name="plotarmor-events", daemon=True).start()
            self._waiting[run] = None
            if len(self._waiting) > MOST_RUNS:
                forgotten = next(iter(self._waiting))
                del self._waiting[forgotten]
                self._incomplete.add(forgotten)
                self.lost += 1
                logger.warning("PlotArmor has too many runs to send and forgets one. Is the service reachable?")
            self._lock.notify_all()

    def _work(self) -> None:
        wait = self._every
        while True:
            with self._lock:
                self._lock.wait_for(lambda: self._closed or bool(self._waiting))
                if not self._waiting:
                    return
                # Let more events come, so that they leave together. Whoever flushes does not wait for it.
                self._lock.wait_for(lambda: self._closed or self._hurry > 0, self._every)
                runs = list(self._waiting)
                self._waiting.clear()
                self._busy = True
            unsent: list[Run] = []
            for number, run in enumerate(runs):
                try:
                    self._send(run)
                except ServiceError as exc:
                    unsent.extend(runs[number:])  # the service is not there for the others either
                    if wait == self._every:
                        logger.warning("PlotArmor cannot send events, and tries again: %s", exc)
                    break
                except Exception as exc:  # noqa: BLE001 - the thread must go on for the other runs
                    unsent.append(run)
                    if wait == self._every:
                        logger.warning("PlotArmor cannot send the events of a run: %s", type(exc).__name__)
            with self._lock:
                self._busy = False
                for run in unsent:
                    self._waiting.setdefault(run)
                self._lock.notify_all()
                wait = min(wait * 2, LONGEST_WAIT) if unsent else self._every
                if unsent:
                    closed: bool = self._lock.wait_for(lambda: self._closed, wait)
                    if closed:
                        return

    def _send(self, run: Run) -> None:
        """Send what the service does not have of a run. Raises ServiceError if it did not take it now."""
        path = f"/v1/runs/{quote(run[2], safe='')}/events"
        while page := self._local.read(*run, self._sent.get(run, 0)):
            batch: list[bytes] = []
            size = len(b'{"events":[],"complete":false}')
            for event in page[:BATCH_EVENTS]:
                data = canonical_json(event.to_dict()).encode()
                size += len(data) + bool(batch)
                if batch and size > BATCH_BYTES:
                    break
                batch.append(data)
            complete = self._is_final_batch(run, page, batch)
            sent = self._post(run, path, batch, complete=complete)
            self._sent[run] = page[sent - 1].seq
            if complete and sent == len(batch):
                self._finalized.add(run)
            if len(self._sent) > MOST_RUNS:
                # A run that is forgotten here is sent again from its start, which the service ignores.
                del self._sent[next(iter(self._sent))]
        if (
            self._is_closing(run)
            and run in self._ended
            and run not in self._incomplete
            and run not in self._finalized
        ):
            self._post(run, path, [], complete=True)
            self._finalized.add(run)

    def _is_closing(self, run: Run) -> bool:
        with self._lock:
            return self._closing and run in self._ended

    def _is_final_batch(self, run: Run, page: Sequence[Event], batch: list[bytes]) -> bool:
        if (
            not batch
            or not self._is_closing(run)
            or run in self._incomplete
            or run not in self._ended
            or len(batch) != len(page)
        ):
            return False
        return not self._local.read(*run, page[-1].seq)

    def _post(self, run: Run, path: str, batch: list[bytes], *, complete: bool = False) -> int:
        """Advance only past an acknowledged batch or an explicit refusal."""
        try:
            envelope = (
                b'{"events":['
                + b",".join(batch)
                + b'],"complete":'
                + (b'true' if complete else b'false')
                + b'}'
            )
            answer = self._client._send("POST", path, envelope)
            stored = answer.get("stored") if isinstance(answer, dict) else None
            # A replay can legitimately add zero new events.
            if type(stored) is not int or not 0 <= stored <= len(batch):
                raise ServiceError("the service did not confirm the event batch")
        except ServiceError as exc:
            if exc.status == 413 and len(batch) > 1:
                return self._post(run, path, batch[: len(batch) // 2], complete=False)
            if exc.status not in (400, 413):
                raise
            self._refused(run, len(batch), exc)
        except (ContractError, Conflict) as exc:
            self._refused(run, len(batch), exc)
        return len(batch)

    def _refused(self, run: Run, events: int, why: Exception) -> None:
        with self._lock:
            self._incomplete.add(run)
            self.lost += events
        logger.warning("The PlotArmor service refused %d events, which stay in the local file: %s", events, why)


def _flush_at_exit(sender: weakref.ref[EventSender]) -> None:
    found = sender()
    if found is not None and found._pid == os.getpid():
        found.flush(2.0)
