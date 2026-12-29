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
    def __init__(self, events: Iterable[Event]) -> None:
        self._started_by = {e.body.child_run_id: e for e in events if isinstance(e.body, Delegation)}

    def before(self, first: Event, second: Event) -> bool:
        if isinstance(second.body, EffectsRead) and second.body.seen is not None:
            # Also in its own run: another thread can call a tool while this one reads.
            return first.seq <= second.body.seen.get(first.run_id, 0)
        if first.run_id == second.run_id:
            return first.seq < second.seq
        if self._leads_to(first, second):
            return True
        if self._leads_to(second, first) or first.at_ms is None or second.at_ms is None:
            return False
        return first.at_ms < second.at_ms

    def _leads_to(self, first: Event, second: Event) -> bool:
        """The run of `second` was started by `first` or after it, by one agent or down a chain of them."""
        start, seen = self._started_by.get(second.run_id), set[str]()
        while start is not None and start.run_id not in seen:
            if start.run_id == first.run_id:
                return first.seq <= start.seq
            seen.add(start.run_id)
            start = self._started_by.get(start.run_id)
        return False
