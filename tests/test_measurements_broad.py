from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from measurements.broad.checker import ExplicitAgent, SCRIPTED_PRICES
from plotarmor.bench.registry import Registry
from plotarmor.bench.trial import run_one
from plotarmor.schema import Subject


class BroadBaseTest(unittest.TestCase):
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
            transcripts[subject] = json.dumps(agent.transcript, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            self.assertEqual(done.subject, subject)
        self.assertEqual(transcripts[Subject.OBSERVE], transcripts[Subject.RAW])
