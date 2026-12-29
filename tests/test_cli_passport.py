from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from plotarmor import cli
from plotarmor.runtime import SqliteEventStore
from plotarmor.schema import Event


class PassportCommandTest(unittest.TestCase):
    def test_it_says_what_was_asked_done_proven_and_missing(self) -> None:
        events = [Event.from_dict(item) for item in json.loads(Path("tests/passports/guarded.json").read_text())]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "events.db"
            store = SqliteEventStore(path)
            try:
                for event in events:
                    store.append(event)
            finally:
                store.close()
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["passport", str(path), events[0].run_id])
        self.assertEqual((code, err.getvalue()), (0, ""))
        text = out.getvalue()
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
