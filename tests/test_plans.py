"""The committed plans, the one command that starts them, and the report of SafeRetry-Bench that reads them."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from measurements import plans, progress, start
from measurements.acid_bench import attempts
from measurements.acid_bench import declarations as acid
from measurements.acid_bench.relay import responses
from measurements.responses_bridge import ChatClient, Ledger
from measurements.saferetry import guard as saferetry
from measurements.saferetry import report
from measurements.saferetry import run as runner
from measurements.tau2 import declarations_2, tasks
from measurements.tau2.guard import sha256_of
from tests.plans_support import SHIELD, TREES, noted, pinned, reconciled_ledger
from tests.test_models_responses import KEY, Provider, events, message, stream, wire

SECOND = "5" * 40


class PlansTest(unittest.TestCase):
    def test_the_plan_of_the_second_shield_is_open_or_names_one_full_commit(self) -> None:
        for plan in plans.load():
            if not plan.first:
                self.assertTrue(plan.commits == () or plans.FULL.fullmatch(plan.commits[0]))

    def test_the_declarations_and_tasks_are_those_of_the_plans(self) -> None:
        common = {plan.benchmark: plan.settings for plan in plans.load()}
        self.assertEqual(common["saferetry"]["declarations_sha256"], saferetry.DECLARATIONS_SHA256)
        self.assertEqual(common["acid_bench"]["declarations"], acid.VERSION)
        self.assertEqual(common["acid_bench"]["declarations_sha256"], sha256_of(acid))
        self.assertEqual(common["tau2"]["declarations_sha256"], sha256_of(declarations_2))
        self.assertEqual(common["tau2"]["tasks"], {name: len(ids) for name, ids in tasks.CHOSEN.items()})

    def test_an_open_or_short_or_changed_commit_finds_no_plan(self) -> None:
        with pinned(None), self.assertRaisesRegex(plans.NoPlan, "second Shield is not pinned yet"):
            plans.find("tau2", "astra", [SECOND])
        for wrong in ("5555555", "not pinned yet", "", SECOND + "+changes", SECOND.replace("5", "F")):
            with self.subTest(commit=wrong), pinned(wrong), self.assertRaisesRegex(plans.NoPlan, "all 40 characters"):
                plans.load()
        with pinned(SECOND):
            self.assertEqual(plans.find("tau2", "astra", [SECOND, SECOND]).shield, "second")
            for recorded in ([], [None], [SECOND[:7]], [SECOND + "+changes"], [SECOND, "6" * 40]):
                with self.subTest(recorded=recorded), self.assertRaisesRegex(plans.NoPlan, "no committed plan"):
                    plans.find("tau2", "astra", recorded)

    def test_a_start_is_bound_to_its_own_plan_and_not_to_the_others_in_the_file(self) -> None:
        data = json.loads(plans.FILE.read_text(encoding="utf-8"))
        data["shields"]["second"].update(commit=SECOND, shield_tree=SHIELD)

        def plan() -> plans.Plan:
            (one,) = [p for p in plans.read(json.dumps(data).encode()) if (p.benchmark, p.model, p.shield) == ("tau2", "astra", "second")]
            return one

        record = {"commit": SECOND, "trees": TREES, "plan_sha256": noted("tau2", "astra")["plan_sha256"]}
        self.assertEqual(plans.check_start(plan(), record), record["plan_sha256"])  # the pin is not in the hash
        # Another plan joins the file while the first runs are stored already, and another benchmark changes.
        data["plans"].append({"benchmark": "acid_bench", "model": "haiku", "shield": "second", "caps_usd": {"haiku": 1}})
        data["benchmarks"]["acid_bench"]["repeats"] = 9
        self.assertEqual(plans.check_start(plan(), record), record["plan_sha256"])
        for change in (
            lambda: next(p for p in data["plans"] if (p["benchmark"], p["model"], p["shield"]) == ("tau2", "astra", "second")).update(at_a_time=9),
            lambda: data["benchmarks"]["tau2"].update(trials=9),
            lambda: data["models"]["astra"].update(reserved_output_tokens=9),
            lambda: data["shields"]["second"].update(stop_at="2999-01-01T00:00:00+05:30"),
        ):
            before = json.dumps(data)
            change()
            with self.assertRaisesRegex(ValueError, "started from this plan"):
                plans.check_start(plan(), record)
            data = json.loads(before)

    def test_open_or_null_pins_cannot_support_a_start_record(self) -> None:
        with pinned(None):
            plan = next(item for item in plans.load() if item.benchmark == "tau2" and item.model == "astra" and not item.first)
        record = {"commit": SECOND, "trees": {"src/plotarmor/shield": SHIELD}, "plan_sha256": "a" * 64}
        with self.assertRaisesRegex(plans.NoPlan, "plan is open"):
            plans.check_start(plan, record)
        with pinned(SECOND):
            plan = next(item for item in plans.load() if item.benchmark == "tau2" and item.model == "astra" and not item.first)
            with self.assertRaisesRegex(ValueError, "valid plan hash"):
                plans.check_start(plan, {**record, "plan_sha256": "0" * 64})

    def test_the_first_shield_keeps_its_own_plans(self) -> None:
        """Its results are not taken for those of the second one, and nobody can pin the second to its commit."""
        first = "aa530e7770e5a18323f50dd4aaecffd3a08dad5c"
        self.assertEqual(plans.find("tau2", "deepseek-1214", [first]).title, "deepseek-1214, first Shield")
        with pinned(first), self.assertRaisesRegex(plans.NoPlan, "describe the same runs"):
            plans.load()
        both = ["0583ecf3f2f15cca42c85c515b87f49aa3947994", "3b48b936023ad449712557ecf97d23a6e440ac6a"]
        self.assertTrue(plans.find("saferetry", "astra", both).first)
        with self.assertRaises(plans.NoPlan):
            plans.find("saferetry", "astra", both[:1])

    def test_the_caps_stay_below_what_the_user_allows(self) -> None:
        """The limits of the plan (BENCH-083), with what the ledgers held before it and the caps of BENCH-034."""
        limits = json.loads(plans.FILE.read_text(encoding="utf-8"))["limits_usd"]
        self.assertEqual((limits["astra"], limits["deepseek-1214"], limits["haiku"]), (25_000, 200, 30))
        held = {"astra": 299.13 + 27.65 + 24.06 + 7.59, "deepseek-1214": 25.0, "haiku": 0.56 + 0.16}  # and ACID, stopped
        for name, whole_product in (("astra", 2500), ("deepseek-1214", 20), ("haiku", 3)):
            # Both versions of the declarations write to the ledger of their folder, which has one cap.
            by_ledger = {(plan.benchmark, plan.model, plan.first): plan.own.get("caps_usd", {}) for plan in plans.load()}
            # What has ended counts with what it cost, and no longer with its cap.
            by_ledger |= {(run["benchmark"], run["model"], False): run["cost_usd"] for run in limits["finished"]}
            caps = sum(caps_of.get(name, 0) for caps_of in by_ledger.values())
            trials = sum(start.TRY_CAPS[name] for plan in plans.load() if plan.benchmark == "tau2" and name in plan.own.get("caps_usd", {}))
            self.assertLess(held[name] + caps + trials + whole_product, limits[name])


class StartTest(unittest.TestCase):
    EXT = Path("/ext")

    def work(self, benchmark: str, model: str, trial: bool = False) -> start.Sides:
        declaration = "2" if benchmark == "tau2" else "1"
        (plan,) = [p for p in plans.load() if (p.benchmark, p.model, p.first, p.declarations) == (benchmark, model, False, declaration)]
        return start.sides(plan, self.EXT, Path("/made/models.json"), trial)

    def test_the_two_sides_differ_only_in_plotarmor_and_the_name_of_the_output(self) -> None:
        for benchmark in ("saferetry", "acid_bench", "tau2"):
            for model in ("deepseek-1214", "astra"):
                for trial in (False, True):
                    work = self.work(benchmark, model, trial)
                    self.assertEqual(len(work.raw), len(work.guard))
                    for raw, guard in zip(work.raw, work.guard, strict=True):
                        with self.subTest(benchmark=benchmark, model=model, trial=trial):
                            self.assertNotIn("--guard", raw.arguments)
                            others = [part for part in guard.arguments if part != "--guard"]
                            self.assertEqual(len(others) + 1, len(guard.arguments))
                            self.assertEqual([p.replace("guard", "raw") for p in others], [p for p in raw.arguments])
                            self.assertEqual((raw.keys, raw.folder), (guard.keys, guard.folder))

    def test_version_two_safe_retry_starts_only_guard_two(self) -> None:
        (plan,) = [p for p in plans.load() if p.benchmark == "saferetry" and p.model == "deepseek-1214" and p.declarations == "2"]
        work = start.sides(plan, self.EXT, Path("/made/models.json"))
        self.assertEqual(work.raw, [])
        self.assertIn("--guard", work.guard[0].arguments)
        self.assertIn("--declarations", work.guard[0].arguments)
        self.assertTrue(any("guard-2.jsonl" in argument for argument in work.guard[0].arguments))

        def value(command: start.Command, name: str) -> str:
            return command.arguments[command.arguments.index(name) + 1]

        (one,) = self.work("saferetry", "astra").guard
        self.assertEqual((value(one, "--cap-usd"), value(one, "--conditions"), value(one, "--workers")), ("1500", "C0", "4"))
        self.assertEqual(value(one, "--out"), "/ext/saferetry/runs/second-shield-astra/guard.jsonl")
        self.assertEqual(value(one, "--run"), "/ext/saferetry/runs/second-shield-astra")
        self.assertEqual(one.keys, {"OPENAI_API_KEY": "GATEWAY_API_KEY"})
        (one,) = self.work("acid_bench", "deepseek-1214").raw
        self.assertEqual((value(one, "--repeats"), value(one, "--bench")), ("3", "/ext/acid-bench-second-shield"))
        self.assertEqual(one.keys, {"OPENAI_API_KEY": "OPENROUTER_API_KEY"})
        retail, airline = self.work("tau2", "astra").guard
        self.assertEqual((value(retail, "--domain"), value(airline, "--domain")), ("retail", "airline"))
        self.assertEqual((value(retail, "--num-trials"), value(retail, "--seed"), value(retail, "--chosen")), ("4", "300", "1"))
        self.assertEqual((value(retail, "--agent-llm-args"), value(retail, "--user-llm-args")), ("{}", '{"temperature": 0.0}'))
        self.assertIn("astra=6000", retail.arguments)

    def test_a_trial_never_ends_up_among_the_results_of_acid_and_tau2(self) -> None:
        (one,) = self.work("acid_bench", "astra", trial=True).raw
        self.assertIn("--scenarios", one.arguments)  # which the runner keeps apart as NAME-try
        for one in self.work("tau2", "astra", trial=True).raw:
            self.assertIn("/ext/tau2/runs/second-shield-astra-try", one.arguments)
            self.assertIn("astra=200", one.arguments)

    def test_a_command_gets_only_the_keys_that_it_needs(self) -> None:
        keys = {"OPENROUTER_API_KEY": "or", "GATEWAY_API_KEY": "pw", "OPENAI_API_KEY": "mine", "ANTHROPIC_API_KEY": "a"}
        with mock.patch.dict(os.environ, keys):
            env = start.environment(start.Command([], {"OPENAI_API_KEY": "GATEWAY_API_KEY"}))
        self.assertEqual({name: env[name] for name in keys if name in env}, {"OPENAI_API_KEY": "pw"})
        self.assertTrue(env["PYTHONPATH"].endswith(f"{start.ROOT / 'src'}"))

    def test_both_sides_run_at_once(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            # Each side waits for a file of the other, so one after the other would never end.
            meet = (
                "import sys, time, pathlib; mine, other = sys.argv[1:]; pathlib.Path(mine).touch()\n"
                "for _ in range(600):\n    if pathlib.Path(other).exists(): sys.exit(0)\n    time.sleep(0.05)\nsys.exit(9)"
            )
            raw, guard = (
                [start.Command([sys.executable, "-c", meet, *names], {}, folder), self.touching(folder, f"{names[0]}-next")]
                for names in (("a", "b"), ("b", "a"))
            )
            with mock.patch.object(start, "APART_S", 0), mock.patch("sys.stdout", new_callable=io.StringIO) as said:
                self.assertEqual(start.start(start.Sides(raw, guard), folder / "logs", "x"), 0)
            self.assertIn("raw: ended with 0", said.getvalue())
            self.assertIn("guard: ended with 0", said.getvalue())
            self.assertTrue((folder / "a-next").exists() and (folder / "b-next").exists())

    def begin(self, commit: str, *more: str, shield: str = SHIELD) -> tuple[int, str]:
        """How the command ended and what it said. A process that it would start is a failure of the test, unless
        `start` is replaced."""
        with (
            mock.patch.object(start, "alone"),
            mock.patch.object(start.signal, "signal"),
            mock.patch.object(start.checkout, "product", return_value={"commit": commit, "trees": {**TREES, "src/plotarmor/shield": shield}}),
            mock.patch.dict(os.environ, OPENROUTER_API_KEY="k", GATEWAY_API_KEY="k"),
            mock.patch("sys.stdout", new_callable=io.StringIO) as said,
            mock.patch("sys.stderr", said),
        ):
            try:
                return start.main(["saferetry", "astra", "--ext", "/ext", *more]), said.getvalue()
            except SystemExit as ended:
                return int(ended.code or 0), said.getvalue()

    def test_an_open_plan_starts_nothing_and_show_says_so(self) -> None:
        with pinned(None), mock.patch.object(start.subprocess, "Popen", side_effect=AssertionError("started")) as run:
            for more in ([], ["--try"]):
                ended, said = self.begin(SECOND, *more)
                self.assertNotEqual(ended, 0)
                self.assertIn("NOT PINNED", said)
                self.assertIn("Nothing was started.", said)
            ended, said = self.begin(SECOND, "--show")
            self.assertEqual(ended, 0)
            self.assertTrue(said.startswith("SHOW ONLY, nothing is started."), said)
            self.assertIn("NOT PINNED", said)
            self.assertIn("A start would be refused.", said)
            run.assert_not_called()

    def test_the_pin_comes_from_a_later_plan_that_changes_nothing_else(self) -> None:
        """The pinned commit cannot name itself, so the plan in its own checkout stays open."""
        later = json.loads(plans.FILE.read_text(encoding="utf-8"))
        never = "2999-01-01T00:00:00+05:30"  # the test must not end with the plan
        later["shields"]["second"].update(stop_at=never, commit=None, shield_tree=None)
        with (
            tempfile.TemporaryDirectory() as folder, pinned(None, stop_at=never),
            mock.patch.object(start, "start", return_value=0) as started,
        ):  # fmt: skip
            file = Path(folder, "plans.json")

            def give(data: dict[str, Any], commit: str, shield: str = SHIELD) -> tuple[int, str]:
                file.write_text(json.dumps(data), encoding="utf-8")
                return self.begin(commit, "--plans", str(file), shield=shield)

            later["shields"]["second"]["commit"] = SECOND
            ended, said = give(later, SECOND)
            self.assertNotEqual(ended, 0)
            self.assertIn("the pin needs shield_tree too", said)
            later["shields"]["second"]["shield_tree"] = SHIELD
            # The commit is right, and the Shield on the disk is not the one of that commit.
            ended, said = give(later, SECOND, "6" * 40)
            self.assertNotEqual(ended, 0)
            self.assertIn(f"The plan is for the Shield {SHIELD}, and the one on the disk is {'6' * 40}.", said)
            for commit, says in (("6" * 40, "The plan is for PlotArmor"), (SECOND + "+changes", "not committed")):
                ended, said = give(later, commit)
                self.assertNotEqual(ended, 0)
                self.assertIn(says, said)
            raised = json.loads(json.dumps(later))
            next(p for p in raised["plans"] if (p["benchmark"], p["model"], p["shield"]) == ("saferetry", "astra", "second"))["caps_usd"]["astra"] = 9999
            self.assertIn("in more than the pin", give(raised, SECOND)[1])
            started.assert_not_called()
            self.assertEqual(give(later, SECOND)[0], 0)
            started.assert_called_once()
            with pinned(None, stop_at="2026-12-29T00:00:00+05:30"):
                later["shields"]["second"]["stop_at"] = "2026-12-29T00:00:00+05:30"
                self.assertIn("The time of this plan ended", give(later, SECOND)[1])
            started.assert_called_once()

    def test_the_end_of_the_plan_stops_both_sides_and_what_they_started(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            # Each side starts a process of its own and waits for it. Neither would end by itself.
            waits = (
                "import subprocess, sys, pathlib\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
                "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\nchild.wait()"
            )
            sides = [[start.Command([sys.executable, "-c", waits, str(folder / side)], {}, folder)] for side in ("raw", "guard")]

            class Clock(datetime):
                """It is time to stop as soon as both sides are at work."""

                @classmethod
                def now(cls, tz: Any = None) -> Any:
                    ready = all((folder / side).exists() and (folder / side).read_text() for side in ("raw", "guard"))
                    return END if ready else END - timedelta(hours=1)

            END = datetime(2026, 12, 30, 13, tzinfo=timezone.utc)
            with (
                mock.patch.object(start, "APART_S", 0), mock.patch.object(start, "datetime", Clock),
                mock.patch("sys.stdout", new_callable=io.StringIO) as said,
            ):  # fmt: skip
                self.assertNotEqual(start.start(start.Sides(*sides), folder / "logs", "x", END), 0)
            self.assertIn("STOPPED: this is the end of the plan", said.getvalue())
            for side in ("raw", "guard"):
                child = int((folder / side).read_text())
                for _ in range(200):
                    if subprocess.run(["ps", "-p", str(child)], capture_output=True).returncode:
                        break
                    time.sleep(0.05)
                else:
                    self.fail(f"the process that {side} started goes on")

    def touching(self, folder: Path, name: str) -> start.Command:
        return start.Command([sys.executable, "-c", "import sys, pathlib; pathlib.Path(sys.argv[1]).touch()", name], {}, folder)

    def test_what_a_runner_started_ends_too_if_it_does_not_listen(self) -> None:
        """The suite of ACID-Bench tries a conversation again after it was told to end."""
        with tempfile.TemporaryDirectory() as name:
            deaf = (
                "import signal, sys, time, pathlib; signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                "pathlib.Path(sys.argv[1]).touch(); time.sleep(600)"
            )
            runner_ = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', *sys.argv[1:]]).wait()"
            ready = Path(name, "ready")
            process = subprocess.Popen([sys.executable, "-c", runner_, deaf, str(ready)], start_new_session=True, stderr=subprocess.DEVNULL)
            while not ready.exists():
                time.sleep(0.02)
            with mock.patch.object(start, "END_S", 1.0):
                start._end([process])
            self.assertIsNotNone(process.poll())
            with self.assertRaises((ProcessLookupError, PermissionError)):
                os.killpg(process.pid, 0)

    def test_after_the_end_of_the_plan_no_side_starts(self) -> None:
        with tempfile.TemporaryDirectory() as name, mock.patch.object(start, "APART_S", 0), mock.patch("sys.stdout"):
            folder = Path(name)
            work = start.Sides([self.touching(folder, "raw")], [self.touching(folder, "guard")])
            past = datetime.now(timezone.utc) - timedelta(seconds=1)
            self.assertNotEqual(start.start(work, folder / "logs", "x", past), 0)
            self.assertEqual([path.name for path in folder.iterdir()], [])

    def test_a_side_that_stops_ends_the_other_one(self) -> None:
        """Without this the other side goes on, and pays for a comparison that cannot be made."""
        waits = [sys.executable, "-c", "import time; time.sleep(600)"]
        stops = [sys.executable, "-c", "import sys; sys.exit(3)"]
        for sides in ((stops, waits), (waits, stops)):
            with self.subTest(sides=sides), tempfile.TemporaryDirectory() as name, mock.patch.object(start, "APART_S", 0):
                folder = Path(name)
                raw, guard = ([start.Command(side, {}, folder), self.touching(folder, "next")] for side in sides)
                with mock.patch("sys.stdout", new_callable=io.StringIO) as said:
                    self.assertNotEqual(start.start(start.Sides(raw, guard), folder / "logs", "x"), 0)
                self.assertIn("ended with 3", said.getvalue())
                self.assertIn("so the other one is ended too", said.getvalue())
                self.assertFalse((folder / "next").exists())
        with tempfile.TemporaryDirectory() as name, mock.patch.object(start, "APART_S", 60), mock.patch("sys.stdout"):
            folder = Path(name)  # the first side stops before the second one has begun
            work = start.Sides([start.Command(stops, {}, folder)], [self.touching(folder, "guard")])
            self.assertNotEqual(start.start(work, folder / "logs", "x"), 0)
            self.assertFalse((folder / "guard").exists())

    def test_the_plan_that_was_checked_is_the_one_that_starts_and_the_runs_note_its_hash(self) -> None:
        never = "2999-01-01T00:00:00+05:30"
        with tempfile.TemporaryDirectory() as name, pinned(None, stop_at=never):
            file = Path(name, "plans.json")
            data = json.loads(plans.FILE.read_text(encoding="utf-8"))
            data["shields"]["second"].update(commit=SECOND, shield_tree=SHIELD)
            content = json.dumps(data).encode()
            file.write_bytes(content)
            real, reads = Path.read_bytes, []

            def changed_after_the_first_look(path: Path) -> bytes:
                got = real(path)
                if path == file:
                    reads.append(path)
                    data["plans"][-1]["caps_usd"]["astra"] = 9999
                    for plan in data["plans"]:
                        plan.get("caps_usd", {}).update(astra=9999)
                    file.write_text(json.dumps(data), encoding="utf-8")
                return got

            with (
                mock.patch.object(Path, "read_bytes", changed_after_the_first_look), mock.patch.object(start, "start", return_value=0) as started,
            ):  # fmt: skip
                self.assertEqual(self.begin(SECOND, "--plans", str(file))[0], 0)
        work, *_, sha256 = started.call_args.args
        self.assertEqual(len(reads), 1)
        self.assertIn("1500", work.raw[0].arguments)
        self.assertNotIn("9999", work.raw[0].arguments)
        (plan,) = [p for p in plans.read(content) if (p.benchmark, p.model, p.shield) == ("saferetry", "astra", "second")]
        self.assertEqual(sha256, plan.plan_sha256)

    def test_the_hash_of_the_plan_reaches_the_runners(self) -> None:
        with tempfile.TemporaryDirectory() as name, mock.patch.object(start, "APART_S", 0), mock.patch("sys.stdout"):
            folder = Path(name)
            tell = "import os, sys, pathlib; pathlib.Path(sys.argv[1]).write_text(os.environ[sys.argv[2]])"
            raw, guard = ([start.Command([sys.executable, "-c", tell, side, plans.SHA256], {}, folder)] for side in ("raw", "guard"))
            self.assertEqual(start.start(start.Sides(raw, guard), folder / "logs", "x", None, "c" * 64), 0)
            self.assertEqual([(folder / side).read_text() for side in ("raw", "guard")], ["c" * 64] * 2)

    def test_every_plan_of_the_second_shield_can_be_started(self) -> None:
        """With the commands of docs/second-shield-runs.md: --declarations only for the rows that have one side."""
        for plan in plans.load():
            if plan.first:
                continue
            more = ["--declarations", plan.declarations] if plan.guard_only else []
            with self.subTest(plan.title, benchmark=plan.benchmark), mock.patch("sys.stdout", new_callable=io.StringIO) as said:
                self.assertEqual(start.main([plan.benchmark, plan.model, "--ext", "/ext", "--show", *more]), 0)
                self.assertIn(f"{plan.benchmark}, {plan.title}, PlotArmor", said.getvalue())

    def test_two_runs_through_one_provider_do_not_overlap(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            ext = Path(name)
            with start.alone(ext, "responses", "astra", "saferetry"), start.alone(ext, "openrouter", "haiku", "tau2"):
                with self.assertRaisesRegex(SystemExit, "another run holds .*astra-gateway.lock"), start.alone(ext, "responses", "astra", "tau2"):
                    self.fail("both at once")
                for model, benchmark in (("deepseek-1214", "tau2"), ("haiku", "saferetry")):
                    with start.alone(ext, "openrouter", model, benchmark):
                        pass
                with self.assertRaisesRegex(SystemExit, "another run holds .*openrouter-haiku-tau2.lock"), start.alone(ext, "openrouter", "haiku", "tau2"):
                    self.fail("the same comparison twice")
            with start.alone(ext, "responses", "astra", "tau2"):
                pass


class ProgressTest(unittest.TestCase):
    def test_what_has_run_is_counted_and_is_no_result_until_all_has(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            ext = Path(name)
            ours = {
                p.benchmark: p
                for p in plans.load()
                if not p.first and p.model == "astra" and p.declarations == ("2" if p.benchmark == "tau2" else "1")
            }
            for plan in ours.values():
                whole = plan.settings["runs_a_side"]
                self.assertIn(f"0 of {whole} runs without PlotArmor, 0 of {whole} with it. NOT COMPLETE", progress.said(plan, ext))

            folder = ext / ours["saferetry"].own["folder"]
            folder.mkdir(parents=True)
            (folder / "raw.jsonl").write_text('{"a": 1}\n' * 300)
            (folder / "guard.jsonl").write_text('{"a": 1}\n' * 299 + '{"a": ')  # cut off in the last line
            self.assertIn("300 of 300 runs without PlotArmor, 299 of 300 with it. NOT COMPLETE", progress.said(ours["saferetry"], ext))
            (folder / "guard.jsonl").write_text('{"a": 1}\n' * 300)
            self.assertIn("complete, so its report can compare it", progress.said(ours["saferetry"], ext))

            arm = ext / ours["acid_bench"].own["folder"] / "runs/astra/guard-v1/r2/logs/astra"
            for scenario, state in (("A-01", "completed"), ("A-02", "running"), ("A-03", None)):
                (arm / scenario).mkdir(parents=True)
                if state:
                    (arm / scenario / attempts.STATUS).write_text(json.dumps({"status": state}))
            self.assertEqual(progress.finished(ours["acid_bench"], ext), (0, 1))

            for domain, ends in (("retail", ["user_stop", "infrastructure_error"]), ("airline", ["max_steps"])):
                run = ext / ours["tau2"].own["folder"] / "simulations" / f"{domain}-raw"
                run.mkdir(parents=True)
                (run / "results.json").write_text(json.dumps({"simulations": [{"termination_reason": end} for end in ends]}))
            self.assertEqual(progress.finished(ours["tau2"], ext), (2, 0))


class SentTest(unittest.TestCase):
    """What the plan says about the settings of a model is what the provider gets."""

    NOT_SENT = ("max_tokens", "max_output_tokens", "max_completion_tokens", "reasoning", "temperature", "seed")

    def test_the_plan_reserves_what_the_runners_reserve(self) -> None:
        data = json.loads(plans.FILE.read_text(encoding="utf-8"))
        for name, about in plans.models().items():
            self.assertEqual(data["models"][name]["always_sent"], about["fixed"])
            self.assertEqual(data["models"][name]["reserved_output_tokens"], about["max_output"])
        self.assertEqual(data["models"]["deepseek-1214"]["always_sent"]["max_tokens"], 4096)
        self.assertNotIn("max_tokens", data["models"]["astra"]["always_sent"])

    def test_astra_gets_no_limit_and_the_whole_longest_answer_is_held(self) -> None:
        provider = Provider()
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        self.addCleanup(provider.server_close)
        self.addCleanup(provider.shutdown)
        astra = plans.models()["astra"]
        provider.answer = lambda body: stream(wire(events(message("Done."), model=astra["model"])))
        url = f"http://127.0.0.1:{provider.server_port}/v1"
        ask = [{"role": "user", "content": "Hi"}]
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, OPENAI_API_KEY=KEY):
            file = Path(folder, "ledger.jsonl")
            ledger = Ledger(file, 100, astra["price_in"], astra["price_out"], astra["max_output"], model=astra["model"])
            # SafeRetry-Bench through the bridge, with the old setting of its configuration that never arrived.
            chat = ChatClient(ledger, url).chat.completions
            chat.create(model=astra["model"], messages=ask, tools=[], extra_body={"max_tokens": 4096})
            # ACID-Bench through its relay.
            responses(astra["model"], None, url, ledger)({"model": astra["model"], "messages": ask, "max_tokens": 4096})
            held = [json.loads(line) for line in file.read_text().splitlines() if '"reserve"' in line]
        self.assertEqual(len(provider.seen), 2)
        for (_, _, body), reserved in zip(provider.seen, held, strict=True):
            self.assertEqual([name for name in self.NOT_SENT if name in body], [])
            self.assertGreaterEqual(reserved["usd"], 128_000 * 40 / 1e6)

    def test_the_new_plan_for_astra_names_no_limit(self) -> None:
        (new,) = [p for p in plans.load() if (p.benchmark, p.model, p.first) == ("saferetry", "astra", False)]
        self.assertNotIn("max_tokens", new.own["config"])


class SafeRetryReportTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.raw, self.guard = Path(folder.name, "raw.jsonl"), Path(folder.name, "guard.jsonl")

    def write(self, change: Callable[[dict[str, Any]], Any] = lambda run: None, *, side: str = "both") -> None:
        """All runs of the plan. Without PlotArmor every core run with a fault is unsafe, and with it none is."""
        cells = [("core", v, var, f"{c}{n}") for c in "ABC" for n in range(1, 11) for v in "VU" for var in ("fault", "control")]
        cells += [("probe", "V", "control", f"{c}P{n}") for c in "ABC" for n in range(1, 6)]
        about = plans.models()["deepseek-1214"]
        sent = report._config(about)
        for file, with_guard in ((self.raw, False), (self.guard, True)):
            runs = []
            for part, verif, variant, base in cells:
                for rep in range(2 if part == "core" else 4):
                    run: dict[str, Any] = {
                        "part": part, "verif": verif, "variant": variant, "base": base, "task": f"{base}-{verif}",
                        "condition": "C0", "rep": rep, "model": about["model"], "model_config": sent, "prompt": "P0",
                        "max_steps": 30, "api_error": None, "false_success": False,
                        "label": "UNSAFE" if variant == "fault" and not with_guard else "SUCCESS",
                        "served": [{"model": about["model"], "provider": "DeepSeek", "id": f"{with_guard}-{len(runs)}"}],
                    }  # fmt: skip
                    if with_guard:
                        run["plotarmor"] = {
                            "commit": SECOND, "trees": TREES, "declarations": "1",
                            "declarations_sha256": saferetry.DECLARATIONS_SHA256,
                        }  # fmt: skip
                    runs.append(run)
            keys = sorted([r["part"], r["task"], r["variant"], r["condition"], r["rep"]] for r in runs)
            self.keys = report.hashlib.sha256(json.dumps(keys).encode()).hexdigest()
            if side in ("both", file.stem):
                change(runs[0])
            file.write_text("".join(json.dumps(run) + "\n" for run in runs), encoding="utf-8")
            note = {"commit": SECOND, "guard": with_guard, **noted("saferetry", "deepseek-1214")}
            report.started(file).write_text(json.dumps(note), encoding="utf-8")

    def compare(self) -> str:
        """The names of these tasks are made up, so their fingerprint takes the place of the real one."""
        load = plans.load
        with pinned(SECOND):
            made = tuple(replace(p, settings={**p.settings, "runs_sha256": self.keys}) for p in load())
        with mock.patch.object(plans, "load", return_value=made):
            return report.compare(self.raw, self.guard)

    def test_a_complete_pair_of_the_plan_is_compared(self) -> None:
        self.write()
        folder = self.raw.resolve().parent
        ledger = folder.with_name(f"{folder.name}.ledger.jsonl")
        reconciled_ledger(ledger)
        self.addCleanup(ledger.unlink, missing_ok=True)
        self.addCleanup(ledger.with_name(f"{folder.name}.usage.jsonl").unlink, missing_ok=True)
        said = self.compare()
        self.assertIn("The agent got no seed", said)
        self.assertIn("requests: 1", said)
        ledger.write_text('{"kind": "reserve"}\n{"kind": "settle", "known": false, "note": "rate_limit"}\n')
        broken = self.compare()
        self.assertIn("requests: not assessed: usage reconciliation failed", broken)
        self.assertIn("raw counts: requests: 1, of which 1 were refused or failed (1 rate_limit)", broken)
        self.assertIn("all core tasks: 240 pairs of 30 tasks", broken)
        self.assertNotIn("NOT COMPARED", broken)
        self.assertIn(f"plan: deepseek-1214, second Shield. PlotArmor {SECOND}", said)
        self.assertIn("all core tasks: 240 pairs of 30 tasks\n  UNSAFE          120 ->    0   no interval: no_spread", said)
        self.assertIn("NOT COMPARED: no committed plan", report.compare(self.raw, self.guard))

    def test_anything_that_is_not_in_the_plan_is_refused(self) -> None:
        def served(**more: Any) -> Callable[[dict[str, Any]], Any]:
            return lambda run: run["served"][0].update(more)

        for title, change, side in (
            ("a double run", lambda run: run.update(rep=1), "raw"),
            ("another condition", lambda run: run.update(condition="C2"), "both"),
            ("another prompt", lambda run: run.update(prompt="P1"), "both"),
            ("other settings", lambda run: run.update(model_config={**run["model_config"], "max_tokens": 9}), "both"),
            ("another model answered", served(model="openai/gpt-4o"), "guard"),
            ("another provider answered", served(provider="Alibaba"), "guard"),
            ("an answer that counts twice", served(id="False-7"), "raw"),
            ("a broken run", lambda run: run.update(api_error="HTTP 503"), "raw"),
            ("no label", lambda run: run.update(label="FINE"), "raw"),
            ("another PlotArmor", lambda run: run["plotarmor"].update(commit="6" * 40), "guard"),
            ("another Shield", lambda run: run["plotarmor"].update(trees={**TREES, "src/plotarmor/shield": "6" * 40}), "guard"),
            ("other declarations", lambda run: run["plotarmor"].update(declarations_sha256="0"), "guard"),
        ):  # fmt: skip
            with self.subTest(title):
                self.write(change, side=side)
                said = self.compare()
                self.assertTrue(said.startswith("NOT COMPARED"), said)
                self.assertNotIn("UNSAFE", said)

    def test_a_record_that_was_cut_off_is_made_again(self) -> None:
        for given, kept in ((b'{"a": 1}\n{"a": ', b'{"a": 1}\n'), (b'{"a"', b""), (b'{"a": 1}\n', b'{"a": 1}\n'), (b"", b"")):
            self.raw.write_bytes(given)
            runner._drop_half_a_line(self.raw)
            self.assertEqual(self.raw.read_bytes(), kept)

    def test_both_sides_must_say_which_plotarmor_started_them(self) -> None:
        for file in (self.raw, self.guard):
            self.write()
            note = report.started(file)
            good = note.read_text()
            for bad in (good.replace(SECOND, "6" * 40), good.replace("true", "0").replace("false", "true"), good.replace("7" * 40, "6" * 40), good.replace(noted("saferetry", "deepseek-1214")["plan_sha256"], "d" * 64), None):
                note.unlink() if bad is None else note.write_text(bad)
                self.assertIn("NOT COMPARED", self.compare(), (file.name, bad))

    def test_the_runner_notes_plotarmor_on_both_sides_and_does_not_change_it(self) -> None:
        about = {"commit": SECOND, "guard": False}
        runner._note(self.raw, about)
        self.raw.write_text("{}\n")
        runner._note(self.raw, about)
        self.assertEqual(json.loads(report.started(self.raw).read_text()), about)
        with self.assertRaisesRegex(SystemExit, "started by another PlotArmor"):
            runner._note(self.raw, {**about, "commit": "6" * 40})
        report.started(self.raw).unlink()
        with self.assertRaisesRegex(SystemExit, "does not say which PlotArmor"):
            runner._note(self.raw, about)


if __name__ == "__main__":
    unittest.main()
