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
from plotarmor.schema import ContractError, Event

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
        self._pid = 0
        self.lost = 0
        # The last events of a program that ends get a short chance to leave.
        atexit.register(_flush_at_exit, weakref.ref(self))

    def append(self, event: Event) -> None:
        self._local.append(event)
        self._note((event.org_id, event.project_id, event.run_id))

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> Sequence[Event]:
        return self._local.read(org_id, project_id, run_id, after_seq)

    def send_run(self, org_id: str, project_id: str, run_id: str) -> None:
        """Send the events of a run in the background, from its start: for a run of an earlier process."""
        self._note((org_id, project_id, run_id))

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
        """Send what is left and stop the thread. False on timeout or loss."""
        with self._lock:
            done = self.flush(timeout)
            self._closed = True
            self._lock.notify_all()
        return done

    def _note(self, run: Run) -> None:
        with self._lock:
            if self._pid != os.getpid():  # the first event, or the first one after a fork
                self._pid, self._busy = os.getpid(), False
                threading.Thread(target=self._work, name="plotarmor-events", daemon=True).start()
            self._waiting[run] = None
            if len(self._waiting) > MOST_RUNS:
                forgotten = next(iter(self._waiting))
                del self._waiting[forgotten]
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
            size = len(b'{"events":[]}')
            for event in page[:BATCH_EVENTS]:
                data = canonical_json(event.to_dict()).encode()
                size += len(data) + bool(batch)
                if batch and size > BATCH_BYTES:
                    break
                batch.append(data)
            sent = self._post(path, batch)
            self._sent[run] = page[sent - 1].seq
            if len(self._sent) > MOST_RUNS:
                # A run that is forgotten here is sent again from its start, which the service ignores.
                del self._sent[next(iter(self._sent))]

    def _post(self, path: str, batch: list[bytes]) -> int:
        """Advance only past an acknowledged batch or an explicit refusal."""
        try:
            answer = self._client._send("POST", path, b'{"events":[' + b",".join(batch) + b"]}")
            stored = answer.get("stored") if isinstance(answer, dict) else None
            # A replay can legitimately add zero new events.
            if type(stored) is not int or not 0 <= stored <= len(batch):
                raise ServiceError("the service did not confirm the event batch")
        except ServiceError as exc:
            if exc.status == 413 and len(batch) > 1:
                return self._post(path, batch[: len(batch) // 2])
            if exc.status not in (400, 413):
                raise
            self._refused(len(batch), exc)
        except (ContractError, Conflict) as exc:
            self._refused(len(batch), exc)
        return len(batch)

    def _refused(self, events: int, why: Exception) -> None:
        with self._lock:
            self.lost += events
        logger.warning("The PlotArmor service refused %d events, which stay in the local file: %s", events, why)


def _flush_at_exit(sender: weakref.ref[EventSender]) -> None:
    found = sender()
    if found is not None and found._pid == os.getpid():
        found.flush(2.0)
