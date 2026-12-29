"""Order relations that recorded events prove across runs.

One run uses event numbers. A delegation and a recorded child end order a child and its caller.
A reading uses `seen` to name the events that its target-system read covered. Wall-clock time never proves order.
"""

from __future__ import annotations

from collections.abc import Iterable

from plotarmor.schema import Delegation, EffectsRead, Event, RunEnded


class Order:
    """Return only order relations that the event record proves."""

    def __init__(self, events: Iterable[Event]) -> None:
        found = list(events)
        self._last: dict[str, int] = {}
        self._started_by: dict[str, Event] = {}
        self._ended: dict[str, Event] = {}
        for event in found:
            self._last[event.run_id] = max(event.seq, self._last.get(event.run_id, 0))
            if isinstance(event.body, Delegation):
                self._started_by[event.body.child_run_id] = event
            if isinstance(event.body, RunEnded):
                self._ended[event.run_id] = event
        self._invalid_readings = {
            (event.run_id, event.seq)
            for event in found
            if isinstance(event.body, EffectsRead) and not self._valid_seen(event)
        }

    def before(self, first: Event, second: Event) -> bool:
        return self.relation(first, second) is True

    def relation(self, first: Event, second: Event) -> bool | None:
        """Return true or false for a proved relation, and None when the order is unknown."""
        if (first.run_id, first.seq) in self._invalid_readings or (second.run_id, second.seq) in self._invalid_readings:
            return None
        if isinstance(first.body, EffectsRead) and first.body.seen is not None:
            return second.seq > first.body.seen.get(second.run_id, 0)
        if isinstance(second.body, EffectsRead) and second.body.seen is not None:
            return first.seq <= second.body.seen.get(first.run_id, 0)
        if first.run_id != second.run_id and (
            isinstance(first.body, EffectsRead) or isinstance(second.body, EffectsRead)
        ):
            if isinstance(second.body, EffectsRead) and self._after_parent_end(first, second):
                return True
            return None
        if first.run_id == second.run_id:
            return first.seq < second.seq
        if self._leads_to(first, second):
            return True
        if self._leads_to(second, first):
            return False
        if self._child_ended_before(first, second):
            return True
        if self._child_ended_before(second, first):
            return False
        return None

    def valid_reading(self, event: Event) -> bool:
        return (event.run_id, event.seq) not in self._invalid_readings

    def _valid_seen(self, event: Event) -> bool:
        if not isinstance(event.body, EffectsRead):
            return True
        seen = event.body.seen
        return seen is None or all(last <= self._last.get(run_id, 0) for run_id, last in seen.items())

    def _leads_to(self, first: Event, second: Event) -> bool:
        """Whether `first` is in an ancestor run before the delegation that leads to `second`."""
        start = self._started_by.get(second.run_id)
        checked: set[str] = set()
        while start is not None and start.run_id not in checked:
            if start.run_id == first.run_id:
                return first.seq <= start.seq
            checked.add(start.run_id)
            start = self._started_by.get(start.run_id)
        return False

    def _after_parent_end(self, first: Event, second: Event) -> bool:
        """A reading after the parent ended follows a recorded child run in the usual joined work."""
        child_end = self._ended.get(first.run_id)
        start = self._started_by.get(first.run_id)
        parent_end = None if start is None else self._ended.get(start.run_id)
        return (
            child_end is not None
            and start is not None
            and parent_end is not None
            and second.run_id == start.run_id
            and first.seq <= child_end.seq
            and start.seq < parent_end.seq < second.seq
        )

    def _child_ended_before(self, first: Event, second: Event) -> bool:
        """Whether a recorded child end puts `first` before a later event of an ancestor run."""
        child = first.run_id
        checked: set[str] = set()
        while child not in checked:
            checked.add(child)
            end = self._ended.get(child)
            start = self._started_by.get(child)
            if end is None or start is None or first.seq > end.seq:
                return False
            if start.run_id == second.run_id:
                return second.seq > start.seq
            child = start.run_id
        return False
