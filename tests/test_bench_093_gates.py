"""Offline BENCH-093 gate tests with synthetic ledger and provider data."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from measurements import openrouter
from measurements.openrouter import ALLOWED, NotAllowed
from measurements.responses_bridge import CapReached, Ledger, bind_run

URL = "https://openrouter.ai/api/v1/chat/completions"


class Bench093GateTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ledger_path = self.root / "spent.jsonl"

    def ledger(self, *, cap: float = 2, model: str = "model") -> Ledger:
        return Ledger(self.ledger_path, cap, 1, 1, 2, model=model)

    def test_cap_and_prices_are_strictly_positive(self) -> None:
        for values in ((0, 1, 1), (-1, 1, 1), (1, 0, 1), (1, -1, 1), (1, 1, 0)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                Ledger(self.ledger_path, values[0], values[1], values[2], values[2], model="model")

    def test_reserve_and_settle_records_are_durable_and_unique(self) -> None:
        ledger = self.ledger()
        ticket = ledger.hold(10)
        records = [json.loads(line) for line in self.ledger_path.read_text().splitlines()]
        self.assertEqual(records[0]["kind"], "reserve")
        self.assertTrue(records[0]["reservation"])
        self.assertEqual(records[0]["reservation"], ticket.reservation)
        ledger.settle(ticket, None, "offline failure")
        records = [json.loads(line) for line in self.ledger_path.read_text().splitlines()]
        self.assertEqual(records[1]["kind"], "settle")
        self.assertEqual(records[1]["reservation"], records[0]["reservation"])
        with self.assertRaises(ValueError):
            ledger.settle(ticket, None)

    def test_cross_process_lock_prevents_two_requests_from_crossing_the_cap(self) -> None:
        program = """
import sys
from pathlib import Path
from measurements.responses_bridge import CapReached, Ledger
ledger = Ledger(Path(sys.argv[1]), 1, 1, 1_000_000, 1, model='model')
try:
    ledger.hold(0)
except CapReached:
    print('refused')
else:
    print('held')
"""
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
        children = [
            subprocess.Popen(
                [sys.executable, "-c", program, str(self.ledger_path)],
                cwd=Path(__file__).parents[1],
                env=env,
                stdout=subprocess.PIPE,
                text=True,
            )
            for _ in range(2)
        ]
        answers = [child.communicate(timeout=30)[0].strip() for child in children]
        self.assertEqual(sorted(answers), ["held", "refused"])

    def test_resume_binding_rejects_a_different_ledger(self) -> None:
        run = self.root / "run"
        ledger = self.ledger()
        bind_run(run, [ledger])
        bind_run(run, [self.ledger()])
        other = Ledger(self.root / "other.jsonl", 2, 1, 1, 2, model="model")
        with self.assertRaises(CapReached):
            bind_run(run, [other])

    def test_model_binding_applies_to_requests_and_responses(self) -> None:
        model = "deepseek/deepseek-v4.1-flash-1214"
        ledger = Ledger(self.ledger_path, 2, 1, 1, 2, model=model)
        with self.assertRaises(CapReached):
            ledger.check_model("other")
        with self.assertRaises(CapReached):
            openrouter.reserve(ledger, {"model": "qwen/qwen3.8-flash", "max_tokens": 2})

    def test_openrouter_allows_one_pinned_provider_model_without_fallback(self) -> None:
        model = "deepseek/deepseek-v4.1-flash-1214"
        openrouter.check(URL, {"model": model, "max_tokens": 2}, output_limit=2)
        for body in (
            {"model": model, "models": ["qwen/qwen3.8-flash"], "max_tokens": 2},
            {"model": model, "n": 2, "max_tokens": 2},
            {"model": model, "max_tokens": 3},
            {"model": model},
        ):
            with self.subTest(body=body), self.assertRaises(NotAllowed):
                openrouter.check(URL, body, output_limit=2)
        for url in ("http://openrouter.ai/api/v1", "https://openrouter.ai.example.com/v1"):
            with self.assertRaises(NotAllowed):
                openrouter.check(url, {"model": model, "max_tokens": 2}, output_limit=2)
        self.assertIn(model, ALLOWED)

    def test_openrouter_duplicate_fields_do_not_reduce_the_reservation(self) -> None:
        model = "qwen/qwen3.8-flash"
        ledger = Ledger(self.ledger_path, 2, 1, 1, 2, model=model)
        ticket = openrouter.reserve(ledger, {"model": model, "max_tokens": 2})[1]
        with self.assertRaises(CapReached):
            openrouter.read_answer(ledger, ticket, b'{"model":"qwen/qwen3.8-flash","model":"other"}')
        records = [json.loads(line) for line in self.ledger_path.read_text().splitlines()]
        self.assertEqual(records[-1]["kind"], "settle")
        self.assertEqual(records[-1]["usd"], records[0]["usd"])


if __name__ == "__main__":
    unittest.main()
