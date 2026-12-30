from __future__ import annotations

import contextlib
import gc
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from plotarmor import cli
from plotarmor.runtime import SqliteEventStore
from plotarmor.schema import Delegation, Event, RunStarted


class PassportCommandTest(unittest.TestCase):
    def _run_command(self, events: list[Event]) -> str:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.db"
            store = SqliteEventStore(path)
            try:
                for event in events:
                    store.append(event)
            finally:
                store.close()
            out, err = io.StringIO(), io.StringIO()
            gc.collect()  # what earlier tests left open must not be reported in here
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["passport", str(path), events[0].run_id])
        self.assertEqual((code, err.getvalue()), (0, ""))
        return out.getvalue()

    def _recorded(self) -> list[Event]:
        return [Event.from_dict(item) for item in json.loads(Path("tests/passports/guarded.json").read_text())]

    def _with_helper(self, recorded: list[Event], *, record: bool) -> list[Event]:
        root = recorded[0]
        child_id = "run-helper-1"
        delegation = Event(
            root.org_id, root.project_id, root.run_id, max(event.seq for event in recorded) + 1,
            (root.at_ms or 0) + 1, Delegation(child_id, "notifier-agent"),
        )
        if not record:
            return [*recorded, delegation]
        started = root.body
        assert isinstance(started, RunStarted)
        context = replace(
            started.context,
            run_id=child_id,
            agent=replace(started.context.agent, name="notifier-agent"),
            parent_run_id=root.run_id,
            root_run_id=root.run_id,
        )
        child_start = Event(root.org_id, root.project_id, child_id, 1, root.at_ms, RunStarted(context, started.tools))
        child_call = replace(recorded[2], run_id=child_id, seq=2, body=replace(recorded[2].body, call_id="helper-call"))
        child_result = replace(recorded[4], run_id=child_id, seq=3, body=replace(recorded[4].body, call_id="helper-call"))
        child_end = Event(root.org_id, root.project_id, child_id, 4, root.at_ms, recorded[-1].body)
        return [*recorded, delegation, child_start, child_call, child_result, child_end]

    def test_a_helper_has_its_own_tool_call_count(self) -> None:
        text = self._run_command(self._with_helper(self._recorded(), record=True))
        self.assertIn("refund-agent made 2 tool calls", text)
        self.assertIn("Its helper notifier-agent made 1 tool call", text)

    def test_a_named_helper_without_a_record_is_not_counted_as_zero(self) -> None:
        text = self._run_command(self._with_helper(self._recorded(), record=False))
        self.assertIn("nothing is on record for it", text)
        self.assertNotIn("helper notifier-agent made 0", text)

    def test_it_says_what_was_asked_done_proven_and_missing(self) -> None:
        events = self._recorded()
        text = self._run_command(events)
        for heading in ("What was asked", "What the agent did", "What is proven", "What is missing"):
            self.assertIn(heading, text)
        self.assertIn("I refunded 50 for order-1.", text)

    def test_it_rejects_an_unknown_run_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.db"
            store = SqliteEventStore(path)
            store.close()
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["passport", str(path), "run-none"])
        self.assertEqual((code, out.getvalue()), (2, ""))
        self.assertIn("has no run run-none", err.getvalue())


if __name__ == "__main__":
    unittest.main()
