"""Wraps the tools of an agent, records its runs and lets the Shield stop repeated writes."""

from plotarmor.runtime.armor import Armor
from plotarmor.runtime.referee import to_run
from plotarmor.runtime.runs import Handoff, Run, current_run
from plotarmor.runtime.store import SqliteEventStore, read_earlier, read_run, read_work

__all__ = [
    "Armor",
    "Handoff",
    "Run",
    "SqliteEventStore",
    "current_run",
    "read_earlier",
    "read_run",
    "read_work",
    "to_run",
]
