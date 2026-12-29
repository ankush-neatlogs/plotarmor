"""BENCH-093: the saved run owns the choice of ledger, including after a crash."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from measurements.responses_bridge import CapReached, Ledger, bind_run


class BudgetBindingTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run = self.root / "run"

    def ledger(self, name: str = "spent", model: str = "test", cap: float = 2) -> Ledger:
        return Ledger(self.root / name, cap, 1, 1_000_000, 1, model=model)

    def test_resume_requires_the_complete_original_set_before_any_request(self) -> None:
        bind_run(self.run, [self.ledger(), self.ledger("second", "user")])
        self.assertTrue((self.run / ".plotarmor-budget.json").is_file())
        bind_run(self.run, [self.ledger("second", "user"), self.ledger()])
        for other in (self.ledger("new"), self.ledger(model="other"), self.ledger(cap=10)):
            with self.assertRaises(CapReached):
                bind_run(self.run, [other, self.ledger("second", "user")])
        with self.assertRaises(CapReached):
            bind_run(self.run, [self.ledger()])

    def test_old_output_is_not_adopted_by_a_new_budget(self) -> None:
        self.run.mkdir()
        (self.run / "partial").touch()
        with self.assertRaises(CapReached):
            bind_run(self.run, [self.ledger()])
        self.assertEqual(list(self.run.iterdir()), [self.run / "partial"])

    def test_replacing_or_truncating_the_file_cannot_reset_the_budget(self) -> None:
        ledger = self.ledger()
        bind_run(self.run, [ledger])
        ledger.hold(1)
        file = self.root / "spent"
        file.write_bytes(b"")
        with self.assertRaises(CapReached):
            bind_run(self.run, [self.ledger()])
        file.rename(self.root / "old")
        with self.assertRaises(CapReached):
            ledger.hold(1)

    def test_original_ledger_survives_process_exit_before_settlement(self) -> None:
        program = """
import os, sys
from pathlib import Path
from measurements.responses_bridge import Ledger, bind_run
p = Path(sys.argv[1])
ledger = Ledger(p / 'spent', 2, 1, 1_000_000, 1, model='test')
bind_run(p / 'run', [ledger])
ledger.hold(0)
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", program, str(self.root)], timeout=30, check=True)
        with self.assertRaises(CapReached):
            bind_run(self.run, [self.ledger("new")])
        restarted = self.ledger()
        bind_run(self.run, [restarted])
        restarted.hold(0)
        with self.assertRaises(CapReached):
            restarted.hold(0)

    def test_reopening_requires_unambiguous_json_lines_and_exact_amounts(self) -> None:
        ledger = self.ledger()
        ledger.settle(ledger.hold(0), None)
        path = self.root / "spent"
        raw = path.read_bytes()
        for original, replacement in (
            (b"\n", b"\r"),
            (b'"cap":2.0', b'"cap":1.99999999999999999'),
            (b'"cap":2.0', b'"cap":1.0,"cap":2.0'),
            (b'"in":1.0', b'"in":1.0000000000000001'),
        ):
            damaged = raw.replace(original, replacement, 1)
            self.assertNotEqual(damaged, raw)
            with self.subTest(value=replacement), self.assertRaises((ValueError, CapReached)):
                path.write_bytes(damaged)
                self.ledger().hold(0)
            self.assertEqual(path.read_bytes(), damaged)
        path.write_bytes(raw[:-1] + b"\r")
        with self.assertRaises(ValueError):
            self.ledger()
        for ending in (b"\n", b"\r\n"):
            path.write_bytes(raw.replace(b"\n", ending))
            self.assertEqual(self.ledger().spent, 1)

    def test_boolean_policy_fields_do_not_match_equal_numbers(self) -> None:
        ledger = self.ledger(cap=1)
        bind_run(self.run, [ledger])
        ticket = ledger.hold(0)
        ledger.settle(ticket, SimpleNamespace(usage=SimpleNamespace(input_tokens=0, output_tokens=0)))
        marker = self.run / ".plotarmor-budget.json"
        binding = marker.read_bytes()
        for file in (self.root / "spent", marker):
            original = file.read_text()
            for field, value in (("cap", True), ("max", True), ("in", False)):
                with self.subTest(file=file.name, field=field):
                    records = list(map(json.loads, original.splitlines()))
                    policy = records[0]["budget"] if file.name == "spent" else next(iter(records[0].values()))[0]
                    policy[field] = value
                    file.write_text("".join(json.dumps(item) + "\n" for item in records))
                    try:
                        with self.assertRaises(CapReached):
                            bind_run(self.run, [self.ledger(cap=1)])
                    finally:
                        file.write_text(original)
                        marker.write_bytes(binding)

    def test_two_processes_cannot_choose_different_ledgers_for_one_run(self) -> None:
        program = """
import sys
from pathlib import Path
from measurements.responses_bridge import CapReached, Ledger, bind_run
p = Path(sys.argv[1])
ledger = Ledger(p / sys.argv[2], 2, 1, 1_000_000, 1, model='test')
try:
    bind_run(p / 'run', [ledger])
    ledger.hold(0)
    print("held")
except CapReached:
    print("refused")
"""
        children = [
            subprocess.Popen([sys.executable, "-c", program, str(self.root), name], text=True, stdout=subprocess.PIPE)
            for name in ("left", "right")
        ]
        try:
            answers = [child.communicate(timeout=30)[0].strip() for child in children]
            self.assertEqual(sorted(answers), ["held", "refused"])
            self.assertEqual([p.returncode for p in children], [0, 0])
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.wait()

    def test_a_past_peak_above_the_cap_cannot_disappear_on_restart(self) -> None:
        ledger = self.ledger(cap=1)
        for _ in range(2):
            token = ledger.hold(0)
            ledger.settle(token, SimpleNamespace(usage=SimpleNamespace(input_tokens=0, output_tokens=0)))
        path = self.root / "spent"
        first, settled, second, final = path.read_bytes().splitlines(keepends=True)
        invalid = first + second + settled + final
        path.write_bytes(invalid)
        with self.assertRaises(CapReached):
            self.ledger(cap=1).hold(0)
        self.assertEqual(path.read_bytes(), invalid)

    def test_invalid_timestamps_cannot_support_a_new_request(self) -> None:
        self.ledger().hold(0)
        path = self.root / "spent"
        record = json.loads(path.read_text())
        for at in (True, None, -1, "0"):
            with self.subTest(at=at):
                path.write_text(json.dumps({**record, "at": at}) + "\n")
                with self.assertRaises(ValueError):
                    self.ledger().hold(0)

    def test_known_overrun_is_retained_and_halts_after_restart(self) -> None:
        ledger = self.ledger()
        bind_run(self.run, [ledger])
        ticket = ledger.hold(0)
        answer = SimpleNamespace(usage=SimpleNamespace(input_tokens=0, output_tokens=2))
        with self.assertRaises(CapReached):
            ledger.settle(ticket, answer)
        self.assertEqual(ledger.spent, 2)
        with self.assertRaises(CapReached):
            self.ledger().hold(0)
