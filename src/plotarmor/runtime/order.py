"""What came first, when two events are of different runs.

The events of one run are numbered. Between two runs there are three witnesses, from the best to the worst:

1. A reading of the effects names the last event of each run that was on record before it looked.
2. A sub-agent does nothing before the event in which it was started.
3. The clocks. They count only if they differ, and only where the first two say nothing: two events in one
   millisecond have no order, and the clock of another machine can be behind.

`before` says True only for what is certain by the best witness that there is. What is not certain is no answer
that helps the agent, so each caller asks for the order that it needs, and never for its opposite.
"""

from __future__ import annotations

from collections.abc import Iterable

from plotarmor.schema import Delegation, EffectsRead, Event


class Order:
    """`events` are all that there is of the work, so that a claim about more than that is noticed."""

    def __init__(self, events: Iterable[Event]) -> None:
        self._started_by: dict[str, Event] = {}
        self._last: dict[str, int] = {}
        for event in events:
            self._last[event.run_id] = max(event.seq, self._last.get(event.run_id, 0))
            if isinstance(event.body, Delegation):
                self._started_by[event.body.child_run_id] = event

    def before(self, first: Event, second: Event) -> bool:
        if isinstance(second.body, EffectsRead) and second.body.seen is not None:
            seen = second.body.seen
            if any(last > self._last.get(run_id, 0) for run_id, last in seen.items()):
                return False  # it says that it saw what is not on record, so nothing that it says counts
            # Also in its own run: another thread can call a tool while this one reads.
            return first.seq <= seen.get(first.run_id, 0)
        if first.run_id == second.run_id:
            return first.seq < second.seq
        if self._leads_to(first, second):
            return True
        if self._leads_to(second, first) or first.at_ms is None or second.at_ms is None:
            return False
        return first.at_ms < second.at_ms

    def is_tie(self, first: Event, second: Event) -> bool:
        """Only the clocks could tell, and both have the same millisecond."""
        if isinstance(second.body, EffectsRead) and second.body.seen is not None or first.run_id == second.run_id:
            return False
        led = self._leads_to(first, second) or self._leads_to(second, first)
        return not led and first.at_ms is not None and first.at_ms == second.at_ms

    def _leads_to(self, first: Event, second: Event) -> bool:
        """The run of `second` was started by `first` or after it, by one agent or down a chain of them."""
        start, seen = self._started_by.get(second.run_id), set[str]()
        while start is not None and start.run_id not in seen:
            if start.run_id == first.run_id:
                return first.seq <= start.seq
            seen.add(start.run_id)
            start = self._started_by.get(start.run_id)
        return False
