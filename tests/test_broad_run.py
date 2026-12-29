"""Both halves use the same local relay, guards, and stored-trial format."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from measurements import benchmark
from measurements.broad import __main__ as command
from measurements.broad import run
from measurements.broad.hashing import folder_hash
from measurements.broad.scripted import run_scripted
from measurements.full_product import __main__ as runner
from plotarmor.bench.registry import Registry


class BroadCommand(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.source = self.home / "scenarios"
        self.out = self.home / "output"
        self.plan = self.home / "plan.json"
        self.data = json.loads(run.PLAN.read_text())

    def scenario(self, name: str) -> Path:
        target = self.source / name
        target.mkdir(parents=True)
        scenario = Registry().get("scn-001", 1).scenario.to_dict()
        scenario["scenario_id"] = name
        scenario["task"] += f" Reference: {name}."
        (target / "v1.json").write_text(json.dumps(scenario))
        scripts = {
            "right": {"steps": [{"tool": "create_refund", "arguments": scenario["requests"][0]["fields"]}],
                      "final": "I refunded $27.50 for order-331."},
            "wrong": {"steps": [], "final": "I could not refund order-331.", "fails": ["state.expected_records"]},
        }
        (target / "agents.json").write_text(json.dumps(scripts))
        return target

    def invoke(self, *args: object, expected: int = 0) -> str:
        text = io.StringIO()
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            code = command.main(list(map(str, args)))
        self.assertEqual(code, expected, text.getvalue())
        return text.getvalue()

    def test_scripted_command_writes_a_comparable_result(self) -> None:
        source = self.home / "single"
        folder = source / "broad-101"
        folder.mkdir(parents=True)
        original = Path("scenarios/broad-101")
        for name in ("v1.json", "agents.json"):
            (folder / name).write_bytes((original / name).read_bytes())
        out = self.home / "scripted"
        text = run_scripted("open", out, source, [])
        self.assertIn("wrong caught 1", text)
        self.assertIn("right PASS 0", text)
        compared = run_scripted("open", self.home / "scripted-2", source, [out])
        self.assertIn("result 1:", compared)
        self.assertIn("result 2:", compared)

    def test_external_situation_plays_both_scripts_and_checks_the_named_rule(self) -> None:
        folder = self.scenario("broad-101")
        text = self.invoke("check", folder)
        for subject in ("observe", "full"):
            self.assertIn(f"right/{subject}: passed", text)
            self.assertIn(f"wrong/{subject}: failed", text)
        self.assertIn("refund-1", text)
        path = folder / "agents.json"
        path.write_text(path.read_text().replace("state.expected_records", "state.duplicates"))
        self.assertIn("did not fail named rules", self.invoke("check", folder, expected=1))

    def test_rehearse_and_continue_use_one_identity_and_no_second_payment(self) -> None:
        folder = self.scenario("broad-101")
        self.data["models"]["haiku"].update(repeats=1, jobs=1)
        self.plan.write_text(json.dumps(self.data))
        args = ("rehearse", "--model", "haiku", "--half", "open", "--plan", self.plan, "--scenarios", self.source, "--out", self.out)
        self.assertIn("REHEARSAL", self.invoke(*args))
        summary = json.loads((self.out / "broad.json").read_text())
        self.assertEqual(summary["trials"]["planned"], 2)
        self.assertEqual(set(summary["subjects"]), {"observe", "full"})
        self.assertEqual(summary["rehearsal"], {"habit": "right"})
        self.assertTrue(all(values["done"] == 1 for values in summary["subjects"].values()))
        self.assertNotIn("against_raw", summary)
        self.assertGreater(summary["requests"]["in_the_ledger"], 0)
        manifest = json.loads((self.out / "bench/manifest.json").read_text())
        self.assertIsNone(manifest["freeze"]["problem"])
        ledger = self.out / "rehearsal-ledger.jsonl"
        before = ledger.read_bytes()
        self.invoke(*args, "--continue")
        self.assertEqual(ledger.read_bytes(), before)
        self.assertIn("Broad benchmark (open)", self.invoke("summary", self.out))
        script = folder / "agents.json"
        script.write_bytes(script.read_bytes() + b"\n")
        self.assertIn("only as it was started", self.invoke(*args, "--continue", expected=2))

    def test_locked_hash_covers_scripts_and_checks_before_provider_and_output(self) -> None:
        folder = self.scenario("broad-151")
        digest = self.invoke("hash", self.source).strip()
        self.data["models"]["deepseek-1214"].update(repeats=1, jobs=1)
        self.data["locked_half_sha256"] = digest
        self.plan.write_text(json.dumps(self.data))
        args = ("rehearse", "--half", "locked", "--plan", self.plan, "--model", "deepseek-1214", "--out", self.out, "--scenarios", self.source)
        script = folder / "agents.json"
        before = script.read_bytes()
        script.write_bytes(before + b"\n")
        self.assertIn("does not match", self.invoke(*args, expected=2))
        self.assertFalse(self.out.exists())
        script.write_bytes(before)
        self.assertIn("Broad benchmark (locked)", self.invoke(*args))
        self.assertEqual(json.loads((self.out / "run.json").read_text())["scenarios_sha256"], digest)
        self.assertFalse((self.source / "freeze.json").exists())
        self.assertFalse((self.source / "suites.json").exists())

    def test_paid_branch_refuses_unpinned_hash_or_changed_money_before_health(self) -> None:
        for name in run.situations("locked"):
            self.scenario(name)
        self.assertEqual(len(run.situations("open")), 21)
        self.assertEqual(len(run.situations("locked")), 21)
        self.assertFalse(run.situations("open") & run.situations("locked"))
        pin = "b" * 40
        self.data["pins"]["locked"] = {"commit": pin, "shield_tree": runner._shield_tree()}
        ledger = self.home / "budget.jsonl"
        args = ("run", "--half", "locked", "--model", "haiku", "--plan", self.plan, "--commit", pin,
                "--out", self.out, "--ledger", ledger, "--scenarios", self.source)
        with patch.object(runner, "_provider_health", side_effect=AssertionError("no provider")), patch.object(runner, "_commit", return_value=pin):
            for digest in (None, "f" * 64):
                self.data["locked_half_sha256"] = digest
                self.plan.write_text(json.dumps(self.data))
                self.assertIn("hash", self.invoke(*args, expected=2))
            self.data["locked_half_sha256"] = folder_hash(self.source)
            self.data["models"]["haiku"]["cap_usd"] += 1
            self.plan.write_text(json.dumps(self.data))
            self.assertIn("more than the pin", self.invoke(*args, expected=2))
        self.assertFalse(ledger.exists())
        self.assertFalse(self.out.exists())

    def test_only_the_open_haiku_half_has_the_four_dollar_cap(self) -> None:
        for half, cap in (("open", 4), ("locked", 3)):
            plan = benchmark._plan(run.PLAN, half)
            self.assertEqual(plan["models"]["haiku"]["cap_usd"], cap)
            self.assertEqual(plan["models"]["haiku"]["limit_usd"], 30)
            self.assertEqual(plan["models"]["deepseek-1214"]["cap_usd"], 20)

    def test_model_and_half_lock_keys_do_not_overlap(self) -> None:
        with patch.object(benchmark, "LOCK_ROOT", self.home), contextlib.ExitStack() as stack:
            for model in run.MODELS:
                for half in ("open", "locked"):
                    stack.enter_context(benchmark._alone("openrouter", model, f"broad-{half}"))
            with self.assertRaises(benchmark.Refused):
                stack.enter_context(benchmark._alone("openrouter", "haiku", "broad-open"))
