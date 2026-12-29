"""docs/benchmark-numbers.md says what the stored results say, and a broken result gives no number."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from measurements import ledgers
from measurements.saferetry import labels
from plotarmor.stats import Measurement
from scripts import benchmark_numbers as numbers

ROOT = Path(__file__).resolve().parents[1]
RESULTS = Path("measurements/saferetry/results")


class PageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.page = (ROOT / numbers.PAGE).read_text(encoding="utf-8")

    def test_the_page_is_what_the_files_give(self) -> None:
        self.assertEqual(self.page, numbers.render(ROOT, self.page), "run python -m scripts.benchmark_numbers")

    def test_missing_evidence_has_no_safety_or_cost_headline(self) -> None:
        headline = numbers.headline(ROOT)
        self.assertNotIn("$", headline)
        self.assertNotIn("points [", headline)
        self.assertEqual(headline.count("NOT_COMPARED"), 10)

        by_hand = re.sub(r"<!-- numbers: [\w-]+ -->\n.*?<!-- end -->", "", self.page, flags=re.DOTALL)
        self.assertIn("| Tables | Files |", by_hand)
        self.assertEqual(by_hand.count("|---|"), 1)

    def test_every_row_says_where_it_comes_from(self) -> None:
        tables = re.findall(r"<!-- numbers: [\w-]+ -->\n(\|.*?)<!-- end -->", self.page, re.DOTALL)
        rows = [line.strip("| ").split(" | ") for table in tables for line in table.splitlines()[2:]]
        self.assertEqual((len(tables), len({len(row) for row in rows})), (7, 2))
        explained = set(re.findall(r"^- \*\*\[(\w)\]\*\*", self.page, re.MULTILINE))
        for row in rows:
            with self.subTest(row=row[:2]):
                date, spend, limits = row[-3:]
                if row[2] == "NOT_COMPARED":
                    self.assertTrue(row[3].startswith("not assessed: "))
                    self.assertEqual(row[4:8], ["not assessed"] * 4)
                    continue
                self.assertRegex(date, r"^\d+ \w{3} (to \d+ \w{3} )?2026$")
                self.assertRegex(spend, r"^\$\d|^not kept$")
                self.assertRegex(row[-4], r"^`[0-9a-f]{7}`|^none in front$")
                self.assertLessEqual(set(re.findall(r"\[(\w)\]", limits)), explained)

    def test_every_link_leads_somewhere(self) -> None:
        for target in re.findall(r"\]\((?!https?:)([^)#]+)", self.page):
            self.assertTrue((ROOT / "docs" / target).exists(), target)

    def test_a_page_without_one_of_the_tables_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "each of these blocks once"):
            numbers.render(ROOT, self.page.replace("<!-- numbers: receipts -->", ""))


class SafeRetryTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        shutil.copytree(ROOT / RESULTS, self.root / RESULTS)
        (self.root / "measurements/tau2").mkdir()
        shutil.copy(ROOT / "measurements/tau2/models.json", self.root / "measurements/tau2/models.json")
        evidence = {
            "reservations": ["reservation-1"],
            "provider_usage_ids": ["response-1"],
            "seeds": [1],
            "scenario_hashes": {"A1": "a" * 64},
            "grade_traces": ["grade-1"],
            "resume_bindings": ["resume-1"],
            "plotarmor_trees": {"src/plotarmor/shield": "tree", "src/plotarmor/runtime": "runtime-tree"},
            "provider_identity": {"provider": "synthetic", "model": "model-1"},
        }
        for path in self.root.glob("measurements/saferetry/results/*.jsonl"):
            lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            lines[0]["evidence"] = evidence
            path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

    def change(self, name: str, change: Callable[[list[dict[str, Any]]], None]) -> None:
        path = self.root / RESULTS / name
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        change(lines)
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

    def test_the_counts_are_those_of_a_plain_count(self) -> None:
        cells = {}
        for side in ("raw", "guard-v1"):
            lines = (ROOT / RESULTS / f"astra-{side}.jsonl").read_text(encoding="utf-8").splitlines()[1:]
            cells[side] = Counter(run["label"] for run in map(json.loads, lines) if run["part"] == "core")
        row = numbers.Pairs(self.root, *numbers.SAFERETRY[3]).row(numbers.UNSAFE, numbers.labeled("UNSAFE"))
        before, after = cells["raw"]["UNSAFE"], cells["guard-v1"]["UNSAFE"]
        self.assertEqual((before, after), (39, 18))
        self.assertEqual(row[2], "39 of 240 (16.2%) → 18 of 240 (7.5%)")
        self.assertTrue(row[3].startswith("−8.8 points ["))

    def test_a_double_run_does_not_stand_in_for_a_missing_one(self) -> None:
        def double(lines: list[dict[str, Any]]) -> None:
            lines[1] = lines[2]

        self.change("astra-guard-v1.jsonl", double)
        with self.assertRaisesRegex(ValueError, "not the same tasks and repeats"):
            numbers.headline(self.root)

    def test_a_file_that_was_cut_off_gives_no_number(self) -> None:
        self.change("haiku-raw.jsonl", lambda lines: lines.pop())
        with self.assertRaisesRegex(ValueError, "haiku-raw.jsonl says 1140 runs and holds 1139"):
            numbers.cells(self.root)

    def test_the_words_do_not_outlive_the_numbers(self) -> None:
        def all_solved(lines: list[dict[str, Any]]) -> None:
            for run in lines[1:]:
                run["label"] = "SUCCESS"

        self.change("qwen-guard-v1.jsonl", all_solved)
        with self.assertRaisesRegex(ValueError, "write the summary anew"):
            numbers.summary(self.root)

    def test_no_difference_is_no_proof_of_equality(self) -> None:
        side = [Measurement(f"task-{i}", "model", 0, 0.0) for i in range(30)]
        self.assertEqual(numbers.difference(side, side), "0.0, no task differs, so there is no interval")
        better = [Measurement(m.scenario, "model", 0, 1.0) for m in side]
        self.assertTrue(numbers.difference(side, better).startswith("not assessed: "))
        self.assertTrue(numbers.difference(side[:3], side[:3]).startswith("not assessed: "))

    def test_missing_evidence_keeps_safe_retry_rows_uncompared(self) -> None:
        for name in ("deepseek-1214-raw.jsonl", "deepseek-1214-guard-v1.jsonl"):
            self.change(name, lambda lines: lines[0].pop("evidence"))
        model = numbers.Pairs(self.root, *numbers.SAFERETRY[0])
        row = model.row(numbers.UNSAFE, numbers.labeled("UNSAFE"))
        self.assertEqual(row[2], "NOT_COMPARED")
        self.assertIn("not assessed", row[3])
        self.assertEqual(row[7], "not assessed")

    def test_mismatched_plotarmor_trees_keep_safe_retry_rows_uncompared(self) -> None:
        evidence = {
            "reservations": ["reservation-1"],
            "provider_usage_ids": ["response-1"],
            "seeds": [1],
            "scenario_hashes": {"A1": "a" * 64},
            "grade_traces": ["grade-1"],
            "resume_bindings": ["resume-1"],
            "plotarmor_trees": {"src/plotarmor/shield": "other-tree", "src/plotarmor/runtime": "runtime-tree"},
        }
        path = self.root / RESULTS / "deepseek-1214-guard-v1.jsonl"
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        lines[0]["evidence"] = evidence
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        row = numbers.Pairs(self.root, *numbers.SAFERETRY[0]).row(numbers.UNSAFE, numbers.labeled("UNSAFE"))
        self.assertEqual(row[2], "NOT_COMPARED")
        self.assertIn("matching PlotArmor/Shield trees", row[3])

    def test_complete_evidence_allows_safe_retry_rows(self) -> None:
        evidence = {
            "reservations": ["reservation-1"],
            "provider_usage_ids": ["response-1"],
            "seeds": [1],
            "scenario_hashes": {"A1": "a" * 64},
            "grade_traces": ["grade-1"],
            "resume_bindings": ["resume-1"],
            "plotarmor_trees": {"src/plotarmor/shield": "tree", "src/plotarmor/runtime": "runtime-tree"},
            "provider_identity": {"provider": "synthetic", "model": "model-1"},
        }
        for name in ("deepseek-1214-raw.jsonl", "deepseek-1214-guard-v1.jsonl"):
            path = self.root / RESULTS / name
            lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            lines[0]["evidence"] = evidence
            path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        model = numbers.Pairs(self.root, *numbers.SAFERETRY[0])
        row = model.row(numbers.UNSAFE, numbers.labeled("UNSAFE"))
        self.assertNotEqual(row[2], "NOT_COMPARED")
        self.assertTrue(row[2].startswith("24 of 240"))


class PublishedEvidenceTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for suite in ("acid_bench", "tau2"):
            (self.root / "measurements" / suite / "results").mkdir(parents=True)
            for name in ("deepseek-1214.csv", "deepseek-1214.run.json"):
                shutil.copy(
                    ROOT / "measurements" / suite / "results" / name,
                    self.root / "measurements" / suite / "results" / name,
                )

    def evidence(self) -> dict[str, Any]:
        return {
            "reservations": ["reservation-1"],
            "provider_usage_ids": ["response-1"],
            "seeds": [1],
            "scenario_hashes": {"task-1": "a" * 64},
            "grade_traces": ["grade-1"],
            "resume_bindings": ["resume-1"],
            "plotarmor_trees": {"src/plotarmor/shield": "tree", "src/plotarmor/runtime": "runtime-tree"},
            "provider_identity": {"provider": "synthetic", "model": "model-1"},
        }

    def test_missing_evidence_keeps_acid_and_tau2_rows_uncompared(self) -> None:
        for suite in ("acid_bench", "tau2"):
            column = "strict" if suite == "acid_bench" else "success"
            row = numbers.published(self.root, suite, suite)("a measure", column, "[X]")
            with self.subTest(suite=suite):
                self.assertEqual(row[2], "NOT_COMPARED")
                self.assertIn("not assessed", row[3])

    def test_complete_evidence_allows_acid_and_tau2_rows(self) -> None:
        for suite in ("acid_bench", "tau2"):
            path = self.root / "measurements" / suite / "results/deepseek-1214.run.json"
            metadata = json.loads(path.read_text(encoding="utf-8"))
            metadata["evidence"] = self.evidence()
            path.write_text(json.dumps(metadata), encoding="utf-8")
            column = "strict" if suite == "acid_bench" else "success"
            row = numbers.published(self.root, suite, suite)("a measure", column, "[X]")
            with self.subTest(suite=suite):
                self.assertNotEqual(row[2], "NOT_COMPARED")
                self.assertIn("→", row[2])


class LabelsTest(unittest.TestCase):
    RUN: dict[str, Any] = {
        **dict.fromkeys(labels.KEPT, "x"), "rep": 0, "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        "served": [{"reasoning_tokens": None}, {"reasoning_tokens": 2}], "state": {"matching_writes": 3},
        "messages": ["the text of the benchmark"],
    }  # fmt: skip

    def guarded(self, tree: str) -> dict[str, Any]:
        did = {"commit": "c", "declarations": "1", "calls": [{"did": "passed"}], "lookups": 1, "waited_s": 0.0}
        return {**self.RUN, "plotarmor": {**did, "trees": {labels.SHIELD: tree}}}

    def lines(self, *runs: dict[str, Any]) -> list[dict[str, Any]]:
        return labels.lines("".join(json.dumps(run) + "\n" for run in runs).encode())

    def test_writes_too_many_are_counted_from_the_state_of_the_systems(self) -> None:
        for state, too_many in (
            ({"matching_writes": 0}, 0),
            ({"matching_writes": 3}, 2),
            ({"effects": 2, "dependent_calls": 5, "premature": True}, 1),
            ({"succeeded_jobs": 1}, 0),
            ({"item_counts": {"a": 1, "b": 0, "c": 3, "d": 2}}, 3),
        ):
            self.assertEqual(labels.written_twice(state), too_many, state)
        with self.assertRaises(StopIteration):
            labels.written_twice({"something_new": 1})

    def test_a_line_keeps_no_text_of_the_benchmark(self) -> None:
        head, line = self.lines(self.RUN)
        self.assertEqual((head["runs"], "shield_tree" in head), (1, False))
        self.assertEqual((line["tokens"], line["reasoning_tokens"], line["written_twice"]), ([7, 3], 2, 2))
        self.assertNotIn("the text of the benchmark", json.dumps(line))

    def test_one_file_is_one_shield(self) -> None:
        self.assertEqual(self.lines(self.guarded("a"), self.guarded("a"))[0]["shield_tree"], "a")
        with self.assertRaisesRegex(SystemExit, "mixes 2 Shields"):
            self.lines(self.guarded("a"), self.guarded("b"))


class LedgerTest(unittest.TestCase):
    def test_a_failed_request_is_held_and_not_spent(self) -> None:
        def reserve(name: str) -> dict[str, Any]:
            return {"at": 0.0, "kind": "reserve", "reservation": name, "usd": 5.0}

        settled = {"at": 86400.0, "kind": "settle", "reservation": "a", "usd": 0.25, "known": True}
        failed = {"at": 5.0, "kind": "settle", "reservation": "b", "usd": 5.0, "known": False}
        old = {"at": 1.0, "usd": 0.5, "known": True, "note": ""}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "ledger.jsonl")
            path.write_text("".join(json.dumps(r) + "\n" for r in (reserve("a"), reserve("b"), settled, failed, old)))
            found = ledgers.summary(path)
        self.assertEqual((found["requests"], found["without_reported_use"]), (3, 1))
        self.assertEqual((found["known_usd"], found["held_usd"]), (0.75, 5.0))
        self.assertEqual((found["from"][:10], found["to"][:10]), ("1970-01-01", "1970-01-02"))


if __name__ == "__main__":
    unittest.main()
