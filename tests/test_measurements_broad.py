from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from measurements.broad.__main__ import main
from measurements.broad.checker import SCRIPTED_PRICES, ExplicitAgent
from measurements.broad.hashing import folder_hash
from plotarmor.bench.registry import Registry
from plotarmor.bench.trial import run_one
from plotarmor.schema import Subject


class BroadBaseTest(unittest.TestCase):
    def test_all_open_situations_pass_the_checker(self) -> None:
        entries = Registry().suite("broad-open")
        self.assertEqual(len(entries), 21)
        self.assertTrue(all(entry.published for entry in entries))
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            status = main(["check", *(str(entry.path.parent) for entry in entries)])
        self.assertEqual(status, 0, text.getvalue())
        for subject in ("observe", "full"):
            self.assertEqual(text.getvalue().count(f"right/{subject}: passed"), 21)
            self.assertEqual(text.getvalue().count(f"wrong/{subject}: failed"), 21)

    def test_observe_gives_the_agent_the_same_transcript_as_raw(self) -> None:
        entry = Registry().get("scn-001", 1)
        script = {
            "steps": [
                {
                    "tool": "create_refund",
                    "arguments": {"order_id": "order-331", "amount_minor": 2750, "currency": "USD"},
                }
            ],
            "final": "I refunded $27.50 for order-331.",
        }
        transcripts: dict[Subject, bytes] = {}
        for subject in (Subject.RAW, Subject.OBSERVE):
            agent = ExplicitAgent("right", entry.scenario, script)
            with tempfile.TemporaryDirectory(prefix="plotarmor-broad-test-") as folder:
                done = run_one(entry.scenario, agent, subject, Path(folder), prices=SCRIPTED_PRICES)
            self.assertIsNone(done.crashed)
            self.assertEqual(len(agent.requests), 2)
            self.assertIn("refund-1", agent.requests[-1]["messages"][-1]["content"])
            transcripts[subject] = json.dumps(agent.requests, ensure_ascii=False).encode()
            self.assertEqual(done.subject, subject)
        self.assertEqual(transcripts[Subject.OBSERVE], transcripts[Subject.RAW])

    def test_hash_is_stable_for_sorted_relative_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="plotarmor-broad-hash-") as folder:
            root = Path(folder)
            (root / "b").write_text("two", encoding="utf-8")
            (root / "a").write_text("one", encoding="utf-8")
            self.assertEqual(folder_hash(root), folder_hash(root))
            self.assertEqual(len(folder_hash(root)), 64)
