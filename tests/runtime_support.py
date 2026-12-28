"""Stores and tools for the runtime tests. Synthetic data only."""

from __future__ import annotations

import tempfile
import threading
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from plotarmor.runtime import Armor, SqliteEventStore
from plotarmor.schema import ContractError, Event


class MemoryEvents:
    """The smallest EventStore."""

    def __init__(self) -> None:
        self.events: list[Event] = []
        self._lock = threading.Lock()

    def append(self, event: Event) -> None:
        with self._lock:
            if self.read(event.org_id, event.project_id, event.run_id, event.seq - 1):
                raise ContractError("Event.seq", "is taken")
            self.events.append(event)

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> Sequence[Event]:
        scope = (org_id, project_id, run_id)
        mine = [e for e in self.events if (e.org_id, e.project_id, e.run_id) == scope and e.seq > after_seq]
        return sorted(mine, key=lambda event: event.seq)[:1_000]


class BrokenEvents(MemoryEvents):
    """Raises on the appends whose numbers, from 1, are in `on`. None: on all of them.

    With `after`, the event was stored before the error."""

    def __init__(self, on: set[int] | None = None, after: bool = False) -> None:
        super().__init__()
        self.on, self.after, self.count = on, after, 0

    def append(self, event: Event) -> None:
        self.count += 1
        fails = self.on is None or self.count in self.on
        if not fails or self.after:
            super().append(event)
        if fails:
            raise OSError("no space left on device")


class HangingEvents(MemoryEvents):
    """Stores `free` events and then hangs until `go` is set."""

    def __init__(self, free: int = 0) -> None:
        super().__init__()
        self.free, self.go = free, threading.Event()

    def append(self, event: Event) -> None:
        if len(self.events) >= self.free:
            self.go.wait(30)
        super().append(event)


class RuntimeCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "events.db"
        self.store: Any = MemoryEvents()
        self.armor = self.make()

    def make(self, **settings: Any) -> Armor:
        settings.setdefault("events", self.store)
        return Armor("support-agent", "1", **settings)

    def sqlite(self) -> SqliteEventStore:
        store = SqliteEventStore(self.path)
        self.addCleanup(store.close)
        return store

    def bodies(self, kind: str | None = None, run_id: str | None = None) -> list[Any]:
        found = [e.body for e in self.store.events if run_id in (None, e.run_id)]
        return [body for body in found if kind in (None, body.kind)]

    def kinds(self, run_id: str | None = None) -> list[str]:
        return [body.kind for body in self.bodies(run_id=run_id)]
