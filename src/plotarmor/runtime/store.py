"""Events in one SQLite file, which many threads and processes may use at once."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Literal

from plotarmor.contract import canonical_json
from plotarmor.interfaces import EventStore
from plotarmor.schema import ContractError, Delegation, Event, ShieldDecision

logger = logging.getLogger("plotarmor")

PAGE = 1_000
_TABLE = """
CREATE TABLE IF NOT EXISTS events (
    org_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event TEXT NOT NULL,
    PRIMARY KEY (org_id, project_id, run_id, seq)
)
"""


class SqliteEventStore:
    """A stored event survives the end of the process at any moment. With `synchronous="FULL"` it
    also survives a loss of power, and each event then waits for the disk.

    The file holds what the agent sent and received, so a new one can be read by its owner only. The
    mode of a file that was there before is not changed, but a warning says when others can read it.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        synchronous: Literal["NORMAL", "FULL"] = "NORMAL",
        busy_seconds: float = 1.5,
    ) -> None:
        if synchronous not in ("NORMAL", "FULL"):
            raise ValueError("synchronous must be NORMAL or FULL")
        self.path = Path(path)
        self._memory = os.fspath(path) == ":memory:"
        self._synchronous = synchronous
        self._busy_seconds = busy_seconds
        if not self._memory:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.touch(mode=0o600)
            if os.name == "posix" and self.path.stat().st_mode & 0o077:
                logger.warning("Other users can open %s, which holds what agents sent. Run: chmod 600", self.path)
        self._open()

    def append(self, event: Event) -> None:
        row = (event.org_id, event.project_id, event.run_id, event.seq, canonical_json(event.to_dict()))
        self._reopen_after_fork()
        with self._lock:
            try:
                self._db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?)", row)
            except sqlite3.IntegrityError as exc:
                message = f"run {event.run_id!r} already has event {event.seq}"
                raise ContractError("Event.seq", message) from exc

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> Sequence[Event]:
        query = (
            "SELECT event FROM events WHERE org_id = ? AND project_id = ? AND run_id = ? AND seq > ? "
            f"ORDER BY seq LIMIT {PAGE}"
        )
        self._reopen_after_fork()
        with self._lock:
            try:
                rows = self._db.execute(query, (org_id, project_id, run_id, after_seq)).fetchall()
            except sqlite3.OperationalError:
                raise
            except sqlite3.DatabaseError as exc:
                raise self._damaged(exc) from exc
        return [Event.from_dict(json.loads(text)) for (text,) in rows]

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _open(self) -> None:
        self._pid = os.getpid()
        self._lock = threading.Lock()
        # Autocommit: each INSERT is a transaction of its own, stored when execute returns.
        database = ":memory:" if self._memory else self.path
        self._db = sqlite3.connect(
            database, timeout=self._busy_seconds, isolation_level=None, check_same_thread=False
        )
        deadline = time.monotonic() + max(self._busy_seconds, 5)
        while True:
            try:
                self._db.execute("PRAGMA journal_mode = WAL")
                self._db.execute(f"PRAGMA synchronous = {self._synchronous}")
                self._db.execute(_TABLE)
                return
            except sqlite3.DatabaseError as exc:
                if not isinstance(exc, sqlite3.OperationalError):
                    self._db.close()
                    raise self._damaged(exc) from exc
                # SQLite does not wait by itself when two processes turn on WAL at the same time.
                if "locked" not in str(exc) or time.monotonic() > deadline:
                    self._db.close()
                    raise
                time.sleep(0.01)

    def _damaged(self, exc: sqlite3.DatabaseError) -> sqlite3.DatabaseError:
        return sqlite3.DatabaseError(
            f"{self.path} is damaged, or is no event file of PlotArmor ({exc}). Move it away, and PlotArmor "
            "makes a new one. The runs in it cannot be checked until you restore it from a backup"
        )

    def _reopen_after_fork(self) -> None:
        """SQLite forbids the use of a connection in a forked process."""
        if self._pid != os.getpid():
            self._inherited = self._db  # not closed here: that would drop the parent's file locks
            self._open()


def read_run(store: EventStore, org_id: str, project_id: str, run_id: str) -> Iterator[Event]:
    """All events of a run, in order."""
    seq = 0
    while page := store.read(org_id, project_id, run_id, seq):
        yield from page
        seq = page[-1].seq


def read_earlier(store: EventStore, work: Iterable[Event]) -> Iterator[Event]:
    """The other runs that made a write which the Shield answered a call in `work` with. `to_run`
    needs them to show who made it."""
    work = list(work)
    seen = {event.run_id for event in work}
    for event in work:
        run_id = event.body.ran_in_run if isinstance(event.body, ShieldDecision) else None
        if run_id is not None and run_id not in seen:
            seen.add(run_id)
            yield from read_run(store, event.org_id, event.project_id, run_id)


def read_work(store: EventStore, org_id: str, project_id: str, run_id: str) -> Iterator[Event]:
    """All events of a run and of the sub-agents that it started."""
    waiting, seen = [run_id], {run_id}
    while waiting:
        for event in read_run(store, org_id, project_id, waiting.pop(0)):
            yield event
            if isinstance(event.body, Delegation) and event.body.child_run_id not in seen:
                seen.add(event.body.child_run_id)
                waiting.append(event.body.child_run_id)
