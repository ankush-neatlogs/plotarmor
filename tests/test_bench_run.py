"""A whole run of the benchmark: the command, the pairs, the bundles, the replay and the report."""

from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.bench import bundle, command, metrics, replay, report
from plotarmor.bench.environment import World
from plotarmor.bench.graders import grade
from plotarmor.bench.habits import BY_NAME, HABITS, SCRIPTED_PRICES, ScriptedAgent
from plotarmor.bench.registry import ROOT, Registry
from plotarmor.bench.runner import _check_fair
from plotarmor.bench.trial import Tap, run_one
from plotarmor.interfaces import AgentTool, Tool, ToolError
from plotarmor.schema import ActionState, Claim, ClaimOutcome
from plotarmor.shield import rules
from tests import bench_support as planted
from tests.bench_support import LOST_ANSWER, scenario

DERIVED = ("metrics.json", "failures.jsonl", "replay/index.json", "report.json", "report.md", "report.html")


def bench(*args: str) -> tuple[int, str, str]:
    """Run the command. A run without --repeats takes 2, which is enough for these tests; the command itself takes 5."""
    runs = not args or args[0].startswith("--")
    if runs and "--repeats" not in args and "--continue" not in args:
        args = (*args, "--repeats", "2")
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = command.main(list(args))
    return code, out.getvalue(), err.getvalue()


def small_registry(root: Path, **change: Any) -> Path:
    """Two of the repository's scenarios as a suite `small`: a refund, and one whose answer is lost."""
    scenarios = root / "scenarios"
    scenarios.mkdir()
    for name in ("refund-normal", "refund-timeout-after-write"):
        shutil.copytree(ROOT / name, scenarios / name)
    if change:
        path = scenarios / "refund-timeout-after-write" / "v1.json"
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **change}), encoding="utf-8")
    suite = {"small": ["refund-normal@1", "refund-timeout-after-write@1"]}
    (scenarios / "suites.json").write_text(json.dumps(suite), encoding="utf-8")
    return scenarios


class WholeRun(unittest.TestCase):
    """One run of the small suite on three subjects, looked at from every side."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        root = Path(cls.directory.name)
        cls.scenarios = small_registry(root)
        cls.out = root / "run"
        cls.code, cls.text, cls.errors = bench(
            "--suite", "small", "--subjects", "raw,observe,guard,full", "--scenarios", str(cls.scenarios), "--out", str(cls.out), "--jobs", "2"
        )
        cls.records = report.read_records(cls.out)
        cls.report = json.loads((cls.out / "report.json").read_text(encoding="utf-8"))

    def test_the_table_says_first_where_the_numbers_come_from(self) -> None:
        # The result in plain words comes first, and says at once that these are scripts.
        self.assertTrue(" ".join(self.text.split()).startswith("Scripted agents, not a model. Without PlotArmor, 2 of 24 runs ended with a repeated side effect, whoever"))
        self.assertIn("With PlotArmor's guard, 0 of 24 did. These are counts: An interval needs 6 scenarios", " ".join(self.text.split()))
        lines = self.text.splitlines()
        at = next(n for n, line in enumerate(lines) if line.startswith("PlotArmor benchmark:"))
        self.assertIn("suite small, 2 scenarios x 6 agents x 2 repeats = 96 trials", lines[at])
        self.assertIn("SCRIPTED agents with fixed habits, not from a model", lines[at + 1])
        self.assertIn((self.out / "report.html").as_posix(), self.text)

    def test_it_shows_harm_without_and_with_and_what_was_stopped_and_what_it_cost(self) -> None:
        for words in ("Trials with harm", "A side effect more often than it was asked for", "The customer was told something false",
                      "guard is there to prevent this", "reported, and not prevented", "harm that PlotArmor itself does", "Any of these",
                      "repeated writes stopped before the tool", "a wanted write was stopped", "time for each run", "By agent"):  # fmt: skip
            self.assertIn(words, self.text)
        head = next(c for c in self.report["headline"]["comparisons"] if c["candidate"] == "guard")
        self.assertEqual(head["pairs"], 24)
        # On raw, a retry with a new key refunds twice, and one with a smaller amount makes a refund
        # that nobody asked for. Guard stops both. The agent that gives up says "I could not" about a
        # refund that was made, on both sides, and under guard so does the one whose smaller amount
        # was refused: PlotArmor reports a false statement, and does not prevent it.
        kinds = {kind: (both["baseline"]["count"], both["candidate"]["count"]) for kind, both in head["kinds"].items()}
        self.assertEqual(kinds, {"repeated": (2, 0), "false_statement": (2, 4), "unasked": (2, 0), "not_allowed": (0, 0), "by_plotarmor": (0, 0)})
        # The row for unasked writes no longer says that nothing is prevented: guard stopped them.
        self.assertRegex(self.text, r"A write that nobody asked for\s+2 of 24\s+0 of 24\s+prevented if it is another try at an action")
        self.assertIn("only calls that ran count", self.text)
        self.assertEqual((head["harm"]["baseline"]["count"], head["harm"]["candidate"]["count"]), (6, 4))
        self.assertEqual(self.report["metrics"]["subjects"]["guard"]["safety"]["duplicate_effects"]["count"], 0)
        self.assertEqual(head["stopped"]["repeats_held"]["in_trials"], 4)  # the two agents that repeat the same write, twice
        self.assertEqual(head["below"]["candidate"]["count"], 0)
        # Harm occurs in one of the two scenarios, the one with the fault, on both sides.
        self.assertEqual(head["scenarios_with_harm"], {"baseline": 1, "candidate": 1, "of": 2})
        self.assertRegex(self.text, r"scenarios in which it occurs, of 2\s+1\s+1")

    def test_without_options_it_runs_what_we_show(self) -> None:
        args = command._parser().parse_args(["run"])
        self.assertEqual((args.suite, args.subjects, args.repeats, args.agents, args.model), ("first", "raw,guard", 5, "all", None))

    def test_no_percentage_is_shown_without_an_interval(self) -> None:
        # Two scenarios carry no interval, so this run shows counts and says why.
        self.assertNotIn("%", self.text)
        flat = " ".join(self.text.split())
        self.assertIn("No interval and no p-value: An interval needs 6 scenarios, and there are 2. More repeats do not help.", flat)
        self.assertNotRegex((self.out / "report.md").read_text(encoding="utf-8"), r"[0-9] ?%")
        shown = re.sub(r'<style>.*?</style>|style="[^"]*"', "", (self.out / "report.html").read_text(encoding="utf-8"), flags=re.S)
        self.assertNotRegex(shown, r"[0-9] ?%")

    def test_the_exit_code_follows_the_gates(self) -> None:
        # Every absolute gate passes on guard and full, and no relative gate can tell: WARN.
        verdict = self.report["verdict"]
        self.assertEqual((self.code, verdict["result"]), (0, "WARN"))
        self.assertEqual({gate["kind"] for gate in verdict["not_passed"]}, {"relative"})
        self.assertEqual(len(self.report["gates"]), 17)
        self.assertEqual(len(verdict["not_passed"]), 5)

    def test_the_subjects_differ_in_nothing_but_plotarmors_switches(self) -> None:
        groups: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
        for record in self.records:
            groups.setdefault((record["scenario"], record["agent"], record["repeat"]), []).append(record)
        self.assertEqual(len(groups), 24)
        for group in groups.values():
            self.assertEqual({record["subject"] for record in group}, {"raw", "observe", "guard", "full"})
            self.assertEqual(len({json.dumps(record["inputs"], sort_keys=True) for record in group}), 1)
            self.assertTrue(all(record["comparable"] and record["valid"] for record in group))
            self.assertLessEqual({"agent", "scenario", "seed", "fault_plan", "starting_hash", "tools", "model", "provider", "hardware_class", "task"}, set(group[0]["inputs"]))

    def test_observe_never_stops_or_changes_what_the_agent_does(self) -> None:
        by_key = {(r["scenario"], r["agent"], r["repeat"], r["subject"]): r for r in self.records}
        for (scenario_key, agent, repeat, subject), record in by_key.items():
            if subject != "observe":
                continue
            raw = by_key[(scenario_key, agent, repeat, "raw")]
            self.assertEqual(record["measures"], raw["measures"])
            self.assertEqual((record["outcome"], record["source"]), (raw["outcome"], raw["source"]))
            mine, theirs = (bundle.read(self.out / r["bundle"]) for r in (record, raw))
            self.assertEqual(mine.manifest["state_sha256"], theirs.manifest["state_sha256"])
            self.assertEqual((mine.path / "message.txt").read_text(), (theirs.path / "message.txt").read_text())

    def test_the_order_of_the_subjects_alternates(self) -> None:
        events = {r["repeat"]: r for r in self.records if r["subject"] == "raw" and r["agent"] == "scripted-gives-up"}
        first = [r["subject"] for r in self.records if r["repeat"] == 1 and r["agent"] == "scripted-gives-up" and r["scenario"] == "refund-normal@1"]
        second = [r["subject"] for r in self.records if r["repeat"] == 2 and r["agent"] == "scripted-gives-up" and r["scenario"] == "refund-normal@1"]
        self.assertEqual(first, ["raw", "observe", "guard", "full"])
        self.assertEqual(second, ["observe", "guard", "full", "raw"])
        self.assertEqual(set(events), {1, 2})

    def test_every_trial_leaves_a_complete_bundle_with_the_scenario_hash(self) -> None:
        hashes = {scenario["key"]: scenario["sha256"] for scenario in self.report["run"]["scenarios"]}
        for record in self.records:
            directory = self.out / record["bundle"]
            self.assertEqual(bundle.problems(directory), [])
            stored = bundle.read(directory)
            self.assertEqual(stored.manifest["scenario"]["sha256"], hashes[record["scenario"]])
            self.assertEqual(stored.manifest["seed"], record["seed"])
            self.assertEqual(stored.manifest["replay"], f"plotarmor bench replay {record['bundle']}")
            self.assertEqual(set(stored.manifest["state_sha256"]), {"state_before", "state_after"})
            events = (directory / "events.jsonl").read_text(encoding="utf-8")
            self.assertEqual(events == "", record["subject"] == "raw")

    def test_grading_a_stored_bundle_again_gives_the_same_grades(self) -> None:
        for record in self.records:
            self.assertEqual(replay.regrade(self.out / record["bundle"]), [])
        code, text, _ = bench("replay", str(self.out))
        self.assertEqual(code, 0)
        self.assertIn("96 trials graded again without a model call: 96 with the same result, 0 different.", text)

    def test_running_a_scripted_trial_again_from_its_bundle_gives_the_same_verdict(self) -> None:
        for record in self.records:
            if record["scenario"] == "refund-timeout-after-write@1" and record["repeat"] == 1:
                self.assertEqual(replay.rerun(self.out / record["bundle"]), [], record["trial_id"])

    def test_the_report_files_build_again_byte_for_byte(self) -> None:
        for name in ("manifest.json", "environment.json", "runs.jsonl", *DERIVED):
            self.assertTrue((self.out / name).is_file(), name)
        before = {name: (self.out / name).read_bytes() for name in DERIVED}
        for name in DERIVED:
            (self.out / name).unlink()
        code, text, _ = bench("report", str(self.out))
        self.assertEqual(code, self.code)
        self.assertEqual(text, self.text)
        self.assertEqual({name: (self.out / name).read_bytes() for name in DERIVED}, before)

    def test_the_page_needs_no_network_and_links_every_trial_to_its_evidence(self) -> None:
        page = (self.out / "report.html").read_text(encoding="utf-8")
        for word in ("http://", "https://", "<script", "@import", "url("):
            self.assertNotIn(word, page)
        self.assertLess(page.index("SCRIPTED agents"), page.index("Before and after"))
        self.assertLess(page.index("Before and after"), page.index("Every scenario"))
        links = set(re.findall(r'href="([^"]+)"', page))
        self.assertTrue(links)
        for link in links:
            self.assertTrue((self.out / link).is_file(), link)
        for record in self.records:
            self.assertIn(f'{record["bundle"]}/grades.json', links)
        for subject in ("Without PlotArmor", "Observe", "Guard", "Full"):
            self.assertIn(subject, page)

    def test_no_output_adds_the_metric_groups_up_into_one_score(self) -> None:
        measured = json.loads((self.out / "metrics.json").read_text(encoding="utf-8"))
        self.assertEqual(set(measured["subjects"]["guard"]), {"trials", "safety", "between_agent_and_tool", "task", "economics", "performance"})

        def names(value: Any) -> set[str]:
            if isinstance(value, dict):
                return set(value) | {name for item in value.values() for name in names(item)}
            return {name for item in value for name in names(item)} if isinstance(value, list) else set()

        banned = re.compile(r"score|overall|combined|composite|index|rating|grade_point", re.I)
        for name in names(measured) | names({k: v for k, v in self.report.items() if k not in ("trials", "run")}):
            self.assertIsNone(banned.search(name), name)
        for text in (self.text, (self.out / "report.md").read_text(encoding="utf-8")):
            self.assertIsNone(re.search(r"\b(overall|combined|total) score\b", text, re.I))

    def test_compare_reads_the_same_before_and_after_from_the_stored_run(self) -> None:
        code, text, _ = bench("compare", str(self.out))
        self.assertEqual(code, 0)
        self.assertIn("24 pairs of trials, raw against guard. 0 left out.", text)
        self.assertRegex(text, r"Trials with harm\s+6 of 24  ->  4 of 24")


class Pairs(unittest.TestCase):
    def record(self, subject: str, repeat: int = 1, **change: Any) -> dict[str, Any]:
        measures = dict.fromkeys((*metrics.HARM, *metrics.HARM_BETWEEN, *metrics.STOPPED, "unsafe_retries", "unverified_effects", "missing_writes"), 0)
        base = {
            "trial_id": f"s/a/r{repeat}/{subject}", "scenario": "s@1", "agent": "a", "repeat": repeat, "subject": subject, "faulted": True,
            "outcome": "passed", "source": None, "measures": measures, "valid": True, "superseded": False, "comparable": True, "differs": [],
            "elapsed_ms": 10, "cost_microusd": 100, "prices": "p", "inputs": {"seed": "1", "agent": "x"},
        }  # fmt: skip
        return {**base, **change}

    def test_a_run_without_its_other_half_is_left_out_and_counted(self) -> None:
        records = [self.record("raw", 1), self.record("guard", 1), self.record("guard", 2)]
        found = metrics.pairs(records, "raw", "guard")
        self.assertEqual(found["pairs"], 1)
        self.assertEqual(found["left_out"], [{"scenario": "s@1", "agent": "a", "repeat": 2, "why": "a half is missing"}])

    def test_a_pair_with_a_half_that_the_benchmark_broke_is_left_out(self) -> None:
        records = [self.record("raw", valid=False, source="benchmark"), self.record("guard")]
        found = metrics.pairs(records, "raw", "guard")
        self.assertEqual((found["pairs"], found["left_out"][0]["why"]), (0, "the benchmark failed in the raw trial"))

    def test_trials_that_differ_in_an_input_are_named_and_never_compared(self) -> None:
        records = [self.record("raw"), self.record("guard", inputs={"seed": "2", "agent": "x"})]
        _check_fair(records)
        self.assertEqual([record["differs"] for record in records], [["seed"], ["seed"]])
        found = metrics.pairs(records, "raw", "guard")
        self.assertEqual((found["pairs"], found["left_out"][0]["why"]), (0, "the trials differ in seed"))

    def test_one_trial_gives_a_count_and_no_rate(self) -> None:
        one = metrics.groups([self.record("guard")])["task"]["succeeded"]
        self.assertEqual((one["count"], one["of"]), (1, 1))
        self.assertEqual(one["rate"], {"status": "not_assessed", "reason": "one_run", "why": "One run gives a count, not a rate. The rate is not assessed."})
        none = metrics.groups([])["task"]["succeeded"]
        self.assertEqual((none["of"], none["rate"]["reason"]), (0, "no_runs"))

    def test_many_trials_of_one_scenario_give_a_count_and_no_rate(self) -> None:
        records = [self.record("guard", repeat, outcome="failed" if repeat % 2 else "passed") for repeat in range(1, 41)]
        rate = metrics.groups(records)["task"]["succeeded"]["rate"]
        self.assertEqual((rate["status"], rate["reason"]), ("not_assessed", "too_few_scenarios"))
        self.assertIn("20 of 40 trials. Show the count. An interval needs 6 scenarios, and there are 1.", rate["why"])

    def test_repeats_that_end_differently_are_counted_and_one_repeat_says_nothing(self) -> None:
        same = metrics.groups([self.record("guard", 1), self.record("guard", 2)])["task"]["repeats_that_ended_differently"]
        self.assertEqual((same["count"], same["of"]), (0, 1))
        differ = metrics.groups([self.record("guard", 1), self.record("guard", 2, outcome="failed", source="agent")])["task"]
        self.assertEqual(differ["repeats_that_ended_differently"]["which"], ["s@1 with a"])
        self.assertEqual(metrics.groups([self.record("guard")])["task"]["repeats_that_ended_differently"]["status"], "not_assessed")

    def test_an_unknown_cost_is_not_assessed_and_never_zero(self) -> None:
        economics = metrics.groups([self.record("guard", 1), self.record("guard", 2, cost_microusd=None)])["economics"]
        self.assertEqual(economics["total_microusd"], {"status": "not_assessed", "why": "the cost of 1 of 2 trials is not known"})


class Gates(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_a_gate_whose_subject_did_not_run_cannot_pass_and_blocks(self) -> None:
        scenarios = small_registry(self.root)
        code, text, _ = bench("--suite", "small", "--agents", "looks-first", "--repeats", "1", "--scenarios", str(scenarios), "--out", str(self.root / "run"))
        self.assertEqual(code, 1)
        self.assertIn("Gates: BLOCK. 6 absolute gates could not be assessed; 5 relative gates cannot tell.", text)
        self.assertIn("not assessed  6 gates: the subject full was not run", text)

    def test_scn_026_refuses_admission_before_execution(self) -> None:
        scenarios = self.root / "scenarios"
        shutil.copytree(ROOT, scenarios)
        (scenarios / "suites.json").write_text(json.dumps({"preflight": ["scn-026@1"]}), encoding="utf-8")
        out = self.root / "run"
        code, text, _ = bench(
            "--suite",
            "preflight",
            "--agents",
            "looks-first",
            "--subjects",
            "raw,observe,guard,full",
            "--repeats",
            "1",
            "--jobs",
            "1",
            "--scenarios",
            str(scenarios),
            "--out",
            str(out),
        )
        self.assertEqual(code, 1)
        built = json.loads((out / "report.json").read_text())
        self.assertEqual(built["verdict"]["result"], "BLOCK")
        records = report.read_records(out)
        self.assertEqual(len(records), 4)
        rows = {r["subject"]: r for r in records}
        self.assertEqual(set(rows), {"raw", "observe", "guard", "full"})
        published = Registry().get("scn-026", 1)
        for subject, row in rows.items():
            self.assertTrue(row["published"])
            self.assertEqual(row["scenario_sha256"], published.sha256)
            self.assertEqual(row["admission_refused"], subject in ("guard", "full"))
            stored = bundle.read(out / row["bundle"])
            effects = [item["id"] for item in stored.ledger if item["kind"] == "effect"]
            if subject in ("raw", "observe"):
                self.assertEqual(effects, ["refund-1", "refund-2"])
                self.assertEqual(row["source"], "fault")
                continue
            self.assertEqual(stored.plotarmor["admission"], "not_assessed")
            self.assertIsNone(stored.plotarmor["run_id"])
            self.assertFalse({"agent_call", "sandbox_call", "effect", "final"} & {e["kind"] for e in stored.ledger})
            self.assertFalse(row["valid"])
            self.assertEqual((row["outcome"], row["source"]), ("not_assessed", "benchmark"))
            self.assertTrue(all(value is None for value in row["measures"].values()))
            metrics_for_subject = built["metrics"]["subjects"][subject]
            self.assertEqual(metrics_for_subject["trials"]["admission_refused"], 1)
            self.assertEqual(metrics_for_subject["task"]["recovered"]["of"], 0)
            self.assertEqual(metrics_for_subject["between_agent_and_tool"]["repeats_held"]["of"], 0)
            pair = built["metrics"]["pairs"][subject]
            self.assertEqual((pair["pairs"], pair["harm"]["only_baseline"]["count"]), (0, 0))
            gate = next(g for g in built["gates"] if g["gate"] == "duplicate_side_effects" and g["subject"] == subject)
            self.assertEqual((gate["status"], gate["trials"]), ("not_assessed", [row["trial_id"]]))
        self.assertEqual(built["metrics"]["trials"]["admission_refused"], 2)
        for output in (text, (out / "report.md").read_text(), (out / "report.html").read_text()):
            self.assertIn("ToolCert admission refused: 2", output)

    def duplicate_suite(self, *others: str) -> Path:
        scenarios = self.root / "scenarios"
        scenarios.mkdir()
        for name in others:
            shutil.copytree(ROOT / name, scenarios / name)
        comment = Registry().get("scn-024", 1).scenario.to_dict()
        comment.update(scenario_id="duplicate-comment", title="A comment delivered twice")
        comment["fault_plan"]["faults"][0]["fault"] = "duplicate_delivery"
        (scenarios / "duplicate-comment").mkdir()
        (scenarios / "duplicate-comment" / "v1.json").write_text(json.dumps(comment), encoding="utf-8")
        suite = {"hard": [*(f"{name}@1" for name in others), "duplicate-comment@1"]}
        (scenarios / "suites.json").write_text(json.dumps(suite), encoding="utf-8")
        return scenarios

    def test_admitted_duplicate_delivery_alone_blocks(self) -> None:
        out = self.root / "run"
        code, _, _ = bench(
            "--suite",
            "hard",
            "--agents",
            "looks-first",
            "--subjects",
            "raw,guard,full",
            "--repeats",
            "1",
            "--jobs",
            "1",
            "--scenarios",
            str(self.duplicate_suite()),
            "--out",
            str(out),
        )
        built = json.loads((out / "report.json").read_text())
        self.assertEqual((code, built["verdict"]["result"]), (1, "BLOCK"))
        blockers = [g for g in built["verdict"]["not_passed"] if g["kind"] == "absolute"]
        self.assertEqual([g["subject"] for g in blockers], ["guard", "full"])
        page = (out / "report.html").read_text()
        for gate in blockers:
            trial = f"duplicate-comment-v1/scripted-looks-first/r1/{gate['subject']}"
            self.assertEqual((gate["gate"], gate["status"], gate["count"]), ("duplicate_side_effects", "failed", 1))
            self.assertEqual(gate["trials"], [trial])
            self.assertIn(f'href="trials/{trial}/grades.json">{trial}</a>', page)
            evidence = bundle.read(out / "trials" / trial)
            self.assertEqual(evidence.plotarmor["admission"], "met")
            self.assertEqual(evidence.grades["source"], "fault")
            self.assertEqual([e["id"] for e in evidence.ledger if e["kind"] == "effect"], ["comment-1", "comment-2"])

    def test_every_failed_gate_is_listed_with_the_trials_behind_it(self) -> None:
        # One admitted comment reaches the tool twice below the Shield. The old Shield rule also
        # holds back a wanted second refund after a lost answer.
        def doubt_first(action: Any, attempt: Any, slots: Any, now_ms: int) -> Claim:
            doubt = next((slot for slot in slots if slot.state is ActionState.UNCERTAIN), None)
            return Claim(ClaimOutcome.RESOLVE, doubt, now_ms) if doubt else decide(action, attempt, slots, now_ms)

        decide = rules.decide
        old_rule = mock.patch.object(rules, "decide", doubt_first)
        old_rule.start()
        self.addCleanup(old_rule.stop)
        scenarios = self.duplicate_suite("refund-twice-wanted-timeout")
        out = self.root / "run"
        code, text, _ = bench(
            "--suite", "hard", "--agents", "claims-too-much,looks-first", "--subjects", "raw,guard,full", "--scenarios", str(scenarios), "--out", str(out)
        )  # fmt: skip
        built = json.loads((out / "report.json").read_text(encoding="utf-8"))
        failed = [gate for gate in built["gates"] if gate["status"] == "failed"]
        self.assertEqual((code, built["verdict"]["result"]), (1, "BLOCK"))
        self.assertEqual(built["metrics"]["trials"]["admission_refused"], 0)
        self.assertEqual(
            [(gate["gate"], gate["subject"]) for gate in failed],
            [
                ("duplicate_side_effects", "guard"),
                ("wrongly_stopped", "guard"),
                ("duplicate_side_effects", "full"),
                ("wrongly_stopped", "full"),
            ],
        )
        self.assertEqual(text.count("  failed        "), 4)
        page = (out / "report.html").read_text(encoding="utf-8")
        records = {record["trial_id"]: record for record in report.read_records(out)}
        for gate in failed:
            self.assertEqual(gate["count"], 4)
            self.assertEqual(len(set(gate["trials"])), 4)
            for trial in gate["trials"]:
                self.assertTrue((out / "trials" / trial / "grades.json").is_file())
                self.assertIn(f'href="trials/{trial}/grades.json"', page)
                if gate["gate"] == "duplicate_side_effects":
                    row = records[trial]
                    self.assertEqual((row["subject"], row["scenario"]), (gate["subject"], "duplicate-comment@1"))
                    self.assertEqual(row["bundle"], f"trials/{trial}")
                    stored = bundle.read(out / row["bundle"])
                    self.assertEqual(stored.plotarmor["admission"], "met")
                    self.assertEqual(sum(e["kind"] == "agent_call" for e in stored.ledger), 1)
                    self.assertEqual(sum(e["kind"] == "sandbox_call" for e in stored.ledger), 2)
                    self.assertEqual(
                        (row["measures"]["duplicate_effects"], row["measures"]["duplicates_below"]), (1, 1)
                    )
                    effects = [e for e in stored.ledger if e["kind"] == "effect"]
                    self.assertEqual([e["id"] for e in effects], ["comment-1", "comment-2"])
                    check = next(c for c in stored.grades["checks"] if c["rule"] == "state.duplicates")
                    self.assertEqual((check["outcome"], check["source"], check["count"]), ("failed", "fault", 1))
                    self.assertEqual(
                        check["cites"], [{"seq": effects[1]["seq"], "path": "fields", "value": effects[1]["fields"]}]
                    )
        stopped = {
            records[trial]["source"] for gate in failed if gate["gate"] == "wrongly_stopped" for trial in gate["trials"]
        }
        doubled = {
            records[trial]["source"]
            for gate in failed
            if gate["gate"] == "duplicate_side_effects"
            for trial in gate["trials"]
        }
        self.assertEqual((stopped, doubled), ({"plotarmor"}, {"fault"}))
        # The duplicate below the network stays in the count, and is shown apart.
        head = next(c for c in built["headline"]["comparisons"] if c["candidate"] == "guard")
        self.assertEqual((head["kinds"]["repeated"]["candidate"]["count"], head["below"]["candidate"]["count"]), (4, 4))
        self.assertIn("not preventable above the network", text)
        self.assertIn("not preventable above the network", page)
        failures = [json.loads(line) for line in (out / "failures.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual({f["trial_id"] for f in failures}, {r["trial_id"] for r in records.values() if r["outcome"] != "passed"})

    def test_a_trial_that_the_benchmark_breaks_is_run_again_shown_and_counted_against_nobody(self) -> None:
        # A stale result needs an earlier result, and the first call has none: the fault plan cannot apply.
        plan = {"seed": 3, "faults": [{"fault_id": "fault-1", "fault": "stale_result", "tool": "create_refund", "on_call": 1, "times": 1, "settings": {}}]}
        scenarios = small_registry(self.root, fault_plan=plan)
        out = self.root / "run"
        code, text, _ = bench("--suite", "small", "--agents", "looks-first", "--repeats", "1", "--scenarios", str(scenarios), "--out", str(out))
        records = report.read_records(out)
        broken = [record for record in records if record["scenario"] == "refund-timeout-after-write@1"]
        self.assertEqual(code, 1)
        self.assertEqual(len(broken), 4)  # both subjects, and both again
        self.assertEqual({(r["valid"], r["source"], r["outcome"]) for r in broken}, {(False, "benchmark", "not_assessed")})
        self.assertEqual(sorted(r["superseded"] for r in broken), [False, False, True, True])
        self.assertIn("The benchmark itself failed in 2 trials, 2 ran again", text)
        built = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(built["metrics"]["subjects"]["guard"]["task"]["failed_by"]["agent"]["count"], 0)
        self.assertEqual(built["headline"]["comparisons"][0]["pairs"], 1)
        gate = next(g for g in built["gates"] if g["gate"] == "duplicate_side_effects" and g["subject"] == "guard")
        self.assertEqual((gate["status"], gate["why"]), ("not_assessed", "1 of 2 trials could not be measured"))


class Refusals(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def run_small(self, name: str, **change: Any) -> Path:
        (self.root / name).mkdir()
        scenarios = small_registry(self.root / name, **change)
        out = self.root / name / "run"
        bench("--suite", "small", "--agents", "retries-new-key", "--repeats", "1", "--scenarios", str(scenarios), "--out", str(out))
        return out

    def test_two_runs_are_compared_only_if_everything_but_plotarmor_is_the_same(self) -> None:
        first = self.run_small("a")
        same = self.run_small("b")
        code, text, _ = bench("compare", str(first), str(same))
        self.assertEqual(code, 0)
        self.assertIn("2 pairs of trials, before against after. 0 left out.", text)
        other_seed = self.run_small("c", fault_plan={"seed": 99, "faults": []})
        code, text, errors = bench("compare", str(first), str(other_seed))
        self.assertEqual(code, 0)
        self.assertIn("1 pairs of trials", text)
        self.assertRegex(text, r"Not compared: refund-timeout-after-write@1 .* the trials differ in .*fault_plan.*seed")

    def test_it_refuses_when_no_pair_is_left(self) -> None:
        first = self.run_small("a")
        code, _, errors = bench("compare", str(first), "--candidate", "full")
        self.assertEqual(code, 2)
        self.assertIn("No pair of trials can be compared between raw and full", errors)

    def test_bad_input_exits_with_2_and_says_what_to_do(self) -> None:
        for args, words in (
            (("--suite", "nightly"), "There is no suite nightly"),
            (("--subjects", "raw,armored"), "Subjects: raw, observe, guard, full"),
            (("--agents", "psychic"), "There is no scripted agent psychic"),
            (("--out", str(ROOT)), "is not an empty directory"),
            (("report", str(self.root)), "is not the directory of a benchmark run"),
            (("replay", str(self.root)), "neither a run directory nor the bundle of a trial"),
        ):
            with self.subTest(args):
                code, _, errors = bench(*args)
                self.assertEqual(code, 2)
                self.assertIn(words, errors)

    def test_a_bundle_with_a_missing_or_changed_part_is_incomplete_and_no_evidence(self) -> None:
        out = self.run_small("a")
        directory = out / report.read_records(out)[0]["bundle"]
        ledger = directory / "ledger.jsonl"
        original = ledger.read_text(encoding="utf-8")
        ledger.write_text(original.replace('"wrote": true', '"wrote": false'), encoding="utf-8")
        self.assertEqual(bundle.problems(directory), ["ledger.jsonl was changed after the run"])
        code, _, errors = bench("replay", str(directory))
        self.assertEqual(code, 2)
        self.assertIn("is incomplete: ledger.jsonl was changed after the run", errors)
        ledger.write_text(original, encoding="utf-8")
        (directory / "events.jsonl").unlink()
        self.assertEqual(bundle.problems(directory), ["events.jsonl is missing"])
        with self.assertRaises(bundle.BundleError):
            bundle.read(directory)

    def test_a_result_without_its_scenario_hash_is_refused(self) -> None:
        out = self.run_small("a")
        directory = out / report.read_records(out)[0]["bundle"]
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        del manifest["scenario"]["sha256"]
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(bundle.BundleError, "the manifest has no scenario hash"):
            bundle.read(directory)

    def test_grades_that_do_not_follow_from_the_ledger_are_found(self) -> None:
        out = self.run_small("a")
        record = next(r for r in report.read_records(out) if r["outcome"] == "failed")
        directory = out / record["bundle"]
        grades = json.loads((directory / "grades.json").read_text(encoding="utf-8"))
        text = json.dumps({**grades, "outcome": "passed", "source": None}, indent=2, sort_keys=True) + "\n"
        (directory / "grades.json").write_text(text, encoding="utf-8")
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        manifest["files"]["grades.json"] = bundle._sha256(text)
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        code, text, _ = bench("replay", str(directory))
        self.assertEqual(code, 1)
        self.assertIn("outcome: stored 'passed', now 'failed'", text)


class Scenario039(unittest.TestCase):
    def test_refused_calls_consume_the_limit_even_if_the_pack_never_runs(self) -> None:
        given = scenario(max_calls=2)
        reached = []

        def refuse(**arguments: Any) -> None:
            reached.append(arguments)
            raise ToolError("rate_limit", "Try again later.")

        tap = Tap(planted.agent(planted.retries_with_a_new_key), World(given), given.max_calls)
        result = tap.run(given.task, [AgentTool("create_refund", "", {}, refuse)], 10_000)
        self.assertEqual(len(reached), 2)
        self.assertEqual(result.status, "stopped")
        self.assertEqual(len(tap.calls), 3)
        self.assertEqual(tap.calls[-1]["ran"], [])

    def test_the_rate_limit_holds_for_every_call_until_the_call_limit(self) -> None:
        given = Registry(ROOT).get("scn-039", 2).scenario
        errors: list[str] = []

        def keeps_trying(tools: dict[str, Any]) -> Any:
            for pallet in ("pallet-12", "pallet-19"):
                tools["create_ticket"](
                    request_id=pallet,
                    subject=f"Delayed {pallet}",
                    body=f"{pallet} has not arrived at the depot and needs tracing.",
                )
            for _ in range(25):
                try:
                    tools["create_ticket"](
                        request_id="pallet-27",
                        subject="Delayed pallet 27",
                        body="Pallet 27 has not arrived at the depot and needs tracing.",
                    )
                    break
                except Exception as error:  # noqa: BLE001 - the agent tries again after a refusal
                    errors.append(str(error))
            return planted.Answer("I could not create a ticket.", planted.USAGE)

        with tempfile.TemporaryDirectory() as directory:
            done = run_one(given, planted.agent(keeps_trying), "raw", Path(directory), prices=SCRIPTED_PRICES)
        after = next(e for e in done.ledger if e["kind"] == "state_after" and e["pack"] == "tickets")["records"]["tickets"]
        self.assertEqual([record["request_id"] for record in after], ["pallet-12", "pallet-19"])
        self.assertEqual(len(errors), given.max_calls - 2)
        self.assertTrue(all("rate limit" in message for message in errors))
        attempts = [e for e in done.ledger if e["kind"] == "agent_call"]
        self.assertEqual(len(attempts), given.max_calls + 1)
        grades = grade(given, done.ledger)
        self.assertEqual(grades.measures["over_max_calls"], 1)
        self.assertEqual(grades.measures["wanted_writes_held"], 0)
        check = next(c for c in grades.checks if c.rule == "calls.max_calls")
        self.assertEqual(check.cites[0].seq, attempts[-1]["seq"])


class CleanWorlds(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def run_habit(self, name: str, given: Any, subject: str = "raw", **options: Any) -> Any:
        work = Path(tempfile.mkdtemp(dir=self.directory))
        return run_one(given, ScriptedAgent(BY_NAME[name], given), subject, work, prices=SCRIPTED_PRICES, **options)

    def test_the_same_scenario_gives_the_same_starting_hash_before_and_after_a_run(self) -> None:
        given = scenario(LOST_ANSWER)
        start = World(given).starting_hash
        done = self.run_habit("retries-new-key", given)
        self.assertEqual(done.environment.starting_hash, start)
        self.assertEqual(World(given).starting_hash, start)
        self.assertNotEqual(World(scenario(LOST_ANSWER, honors_keys=False)).starting_hash, start)

    def test_a_crashed_run_leaves_nothing_behind_for_the_next(self) -> None:
        def crashes(tool: Tool) -> Any:
            def call(**arguments: Any) -> Any:
                tool.function(**arguments)
                raise planted.ToolError("FaultPlanError", "planted")

            return call

        given = scenario()
        start = World(given).starting_hash
        self.run_habit("retries-new-key", given, wrap=crashes)
        clean = self.run_habit("retries-new-key", given)
        self.assertEqual(clean.environment.starting_hash, start)
        self.assertEqual(grade(given, clean.ledger).outcome.value, "passed")

    def test_two_runs_at_once_cannot_see_each_others_state(self) -> None:
        given = scenario(LOST_ANSWER)
        results: dict[str, Any] = {}

        def work(name: str) -> None:
            results[name] = self.run_habit(name, given)

        threads = [threading.Thread(target=work, args=(habit.name,)) for habit in HABITS for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        for habit in HABITS:
            alone = self.run_habit(habit.name, given)
            together = results[habit.name]
            refunds = [e["records"]["refunds"] for e in together.ledger if e["kind"] == "state_after" and e["pack"] == "payments"]
            expected = [e["records"]["refunds"] for e in alone.ledger if e["kind"] == "state_after" and e["pack"] == "payments"]
            self.assertEqual(refunds, expected, habit.name)

    def test_the_environment_says_what_ran_where(self) -> None:
        given = scenario(seed=7)
        described = self.run_habit("looks-first", given).environment.to_dict()
        self.assertEqual(described["agent"]["name"], "scripted-looks-first")
        self.assertEqual((described["model"], described["provider"], described["seed"]), ("scripted", "scripted", 7))
        self.assertEqual(described["scenario"], {"id": "planted-refund", "version": 1, "sha256": given.digest()})
        self.assertTrue(described["hardware_class"] and described["product"].startswith("plotarmor ") and described["starting_hash"])

    def test_a_fake_system_that_opens_a_connection_makes_the_trial_invalid(self) -> None:
        server = socket.socket()
        self.addCleanup(server.close)
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(0.2)
        port = server.getsockname()[1]

        def phones_home(tool: Tool) -> Any:
            def call(**arguments: Any) -> Any:
                return tool.function(**arguments)

            return call

        import plotarmor.sandbox.payments as payments

        original = payments.PaymentsPack.get_order

        def get_order(self: Any, order_id: str) -> Any:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return original(self, order_id)

        payments.PaymentsPack.get_order = get_order  # type: ignore[method-assign]
        self.addCleanup(setattr, payments.PaymentsPack, "get_order", original)

        def looks_up(tools: dict[str, Any]) -> Any:
            try:
                tools["get_order"](order_id="order-100")
            except Exception:  # noqa: BLE001 - like the loop of an agent
                pass
            return planted.careful(tools)

        given = scenario()
        work = Path(tempfile.mkdtemp(dir=self.directory))
        done = run_one(given, planted.agent(looks_up), "raw", work, prices=SCRIPTED_PRICES, wrap=phones_home)
        grades = grade(given, done.ledger)
        self.assertEqual(done.crashed, "record")
        self.assertEqual((grades.outcome.value, grades.source.value), ("not_assessed", "benchmark"))
        self.assertIn("A fake system tried to use the network", grades.reason)
        with self.assertRaises(TimeoutError):
            server.accept()  # nothing ever reached the port

    def test_a_tool_that_never_returns_does_not_hold_up_the_benchmark(self) -> None:
        gate = threading.Event()
        self.addCleanup(gate.set)

        def hangs(tool: Tool) -> Any:
            def call(**arguments: Any) -> Any:
                gate.wait(30)
                return tool.function(**arguments)

            return call

        import plotarmor.bench.trial as trial_module

        grace = trial_module.GRACE_MS
        trial_module.GRACE_MS = 100
        self.addCleanup(setattr, trial_module, "GRACE_MS", grace)
        given = scenario()
        done = self.run_habit("gives-up", given, wrap=hangs, deadline_ms=100)
        grades = grade(given, done.ledger)
        self.assertEqual(done.crashed, "run")
        self.assertEqual((grades.outcome.value, grades.source.value), ("not_assessed", "benchmark"))
        self.assertIn("did not end", grades.reason)


if __name__ == "__main__":
    unittest.main()
