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

    def test_every_table_with_numbers_is_generated(self) -> None:
        by_hand = re.sub(r"<!-- numbers: [\w-]+ -->\n.*?<!-- end -->", "", self.page, flags=re.DOTALL)
        self.assertIn("| Tables | Files |", by_hand)
        self.assertEqual(by_hand.count("|---|"), 1)

    def test_every_row_says_where_it_comes_from(self) -> None:
        tables = re.findall(r"<!-- numbers: [\w-]+ -->\n(\|.*?)<!-- end -->", self.page, re.DOTALL)
        rows = [line.strip("| ").split(" | ") for table in tables for line in table.splitlines()[2:]]
        self.assertEqual((len(tables), len({len(row) for row in rows})), (9, 3))
        explained = set(re.findall(r"^- \*\*\[(\w)\]\*\*", self.page, re.MULTILINE))
        for row in rows:
            with self.subTest(row=row[:2]):
                date, spend, limits = row[-3:]
                if "not measured yet" in row:
                    continue
                self.assertRegex(spend, r"^\$\d|^not kept$|^list-price only:|^not assessed:")
                self.assertRegex(row[-4], r"^`[0-9a-f]{7}`|^none in front$")
                self.assertLessEqual(set(re.findall(r"\[(\w)\]", limits)), explained)

    def test_every_link_leads_somewhere(self) -> None:
        for target in re.findall(r"\]\((?!https?:)([^)#]+)", self.page):
            self.assertTrue((ROOT / "docs" / target).exists(), target)

    def test_a_page_without_one_of_the_tables_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "each of these blocks once"):
            numbers.render(ROOT, self.page.replace("<!-- numbers: receipts -->", ""))


class HeadlineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.page = (ROOT / "docs/headline.md").read_text(encoding="utf-8")

    def test_headline_uses_current_stored_intervals(self) -> None:
        for spec in numbers.SAFERETRY[:3]:
            model = numbers.Pairs(ROOT, *spec)
            for measure, label in ((numbers.UNSAFE, "UNSAFE"), (numbers.SUCCESS, "SUCCESS")):
                row = model.row(measure, numbers.labeled(label))
                with self.subTest(model=model.name, measure=measure):
                    before, after = row[2].split(" → ")
                    self.assertIn(before, self.page)
                    self.assertIn(after, self.page)
                    self.assertIn(row[3], self.page)

    def test_headline_has_generated_evidence_and_no_column_legend(self) -> None:
        self.assertIn("Costs are list prices computed from tokens, not bills.", self.page)
        self.assertNotIn("What the columns mean", self.page)
        self.assertNotIn("Evidence status", self.page)

    def test_demo_script_counts_match_first_shield_source(self) -> None:
        page = (ROOT / "docs/demo-script.md").read_text(encoding="utf-8")
        rows = re.findall(r"\| (DeepSeek V4\.1 Flash 1214|Claude Haiku 5\.5|Qwen3\.8 Flash|GPT-6\.3 Astra) \| (\d+) → (\d+) \| (\d+) → (\d+) \|", page)
        self.assertEqual(len(rows), 4)
        for title, unsafe_before, unsafe_after, success_before, success_after in rows:
            spec = next(spec for spec in numbers.SAFERETRY if spec[1] == title)
            model = numbers.Pairs(ROOT, *spec)
            unsafe = model.row(numbers.UNSAFE, numbers.labeled("UNSAFE"))[2].split(" → ")
            success = model.row(numbers.SUCCESS, numbers.labeled("SUCCESS"))[2].split(" → ")
            with self.subTest(model=title):
                self.assertEqual((unsafe_before, unsafe_after), (unsafe[0].split()[0], unsafe[1].split()[0]))
                self.assertEqual((success_before, success_after), (success[0].split()[0], success[1].split()[0]))

    def test_improved_rows_include_released_models_only(self) -> None:
        page = (ROOT / "docs/benchmark-numbers.md").read_text(encoding="utf-8")
        self.assertIn("Claude Haiku 5.5 | improved Shield", page)
        self.assertNotIn("Qwen3.8 Flash | improved Shield", page)
        self.assertNotIn("GPT-6.3 Astra | improved Shield", page)
        self.assertIn("improved Shield, declarations version 2, side ran later", page)

    def test_headline_has_released_rows_and_acid_reason(self) -> None:
        page = (ROOT / "docs/headline.md").read_text(encoding="utf-8")
        self.assertIn("25 of 240 (10.4%)", page)
        self.assertIn("5 of 240 (2.1%)", page)
        self.assertIn("141 of 240 (58.8%)", page)
        self.assertIn("156 of 240 (65.0%)", page)
        self.assertIn("We went through the ten pairs behind most of it one by one.", page)
        self.assertIn("In eight, PlotArmor had done nothing", page)
        self.assertIn("In two, its own reads used up", page)
        self.assertIn("We found no harm by PlotArmor, and three repeats are too few to rule it out.", page)
        self.assertIn("Claude Haiku 5.5: no difference shown", page)
        self.assertIn("Crash and restart: DeepSeek V4.1 Flash 1214 26 → 17, Claude Haiku 19 → 20", page)
        self.assertIn("PlotArmor held nothing back", page)
        self.assertNotIn("Cost was $8.41", page)
        self.assertNotIn("Request count was not assessed", page)
        self.assertNotIn("Tau task success", page)
        self.assertLess(page.index("three repeats are too few"), page.index("**tau2-bench"))
        for model, count in (("deepseek-1214", 3324), ("haiku", 2729)):
            result = json.loads((ROOT / "measurements/saferetry/results" / f"second-{model}.json").read_text(encoding="utf-8"))
            self.assertEqual(result["request_count"], count)

        for phrase in ("GPT-6 Luna", "independent reviewer", "reviewer signed"):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, self.page)


class SafeRetryTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        shutil.copytree(ROOT / RESULTS, self.root / RESULTS)
        (self.root / "measurements/tau2").mkdir()
        shutil.copy(ROOT / "measurements/tau2/models.json", self.root / "measurements/tau2/models.json")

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
        row = numbers.Pairs(ROOT, *numbers.SAFERETRY[3]).row(numbers.UNSAFE, numbers.labeled("UNSAFE"))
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

    def test_the_headline_changes_with_stored_improved_rows(self) -> None:
        page = numbers.headline_document(ROOT)
        self.assertIn("25 of 240 (10.4%) → 5 of 240 (2.1%)", page)
        self.assertIn("28 of 60 (46.7%) → 7 of 60 (11.7%)", page)

    def test_no_difference_is_no_proof_of_equality(self) -> None:
        side = [Measurement(f"task-{i}", "model", 0, 0.0) for i in range(30)]
        self.assertEqual(numbers.difference(side, side), "0.0, no task differs, so there is no interval")
        better = [Measurement(m.scenario, "model", 0, 1.0) for m in side]
        self.assertTrue(numbers.difference(side, better).startswith("not assessed: "))
        self.assertTrue(numbers.difference(side[:3], side[:3]).startswith("not assessed: "))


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
    def test_a_report_counts_the_refused_requests_and_never_guesses(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "ledger.jsonl")
            self.assertIn("not assessed", ledgers.requests([path]))
            path.touch()
            self.assertIn("not assessed", ledgers.requests([path]))
            records = [{"kind": "reserve"}] * 5  # the last one never got an answer
            records += [{"kind": "settle", "known": True, "note": ""}] + [{"kind": "settle", "known": False, "note": "HTTP 503"}] * 2
            records.append({"kind": "settle", "known": False, "note": "HTTP 429"})
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            self.assertEqual(ledgers.requests([path]), "requests: 5, of which 3 were refused or failed (1 HTTP 429, 2 HTTP 503)")
            path.write_text("{}\n")
            self.assertIn("not assessed", ledgers.requests([path]))

    def test_open_reservations_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "ledger.jsonl")
            path.write_text(json.dumps({"at": 0.0, "kind": "reserve", "reservation": "open", "usd": 2.5}) + "\n")
            found = ledgers.summary(path)
        self.assertEqual((found["open_reservations"], found["reserved_usd"]), (1, 2.5))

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


class StoredResultTest(unittest.TestCase):
    def _result(self, unsafe_after: Callable[[int, int], int], success_after: Callable[[int, int], int], baseline: int = 1) -> dict[str, Any]:
        def row(name: str, after: Callable[[int, int], int]) -> dict[str, Any]:
            before, current = [], []
            for task in range(30):
                for repeat in range(2):
                    before.append({"scenario": f"task-{task}", "repeat": repeat, "value": baseline})
                    current.append({"scenario": f"task-{task}", "repeat": repeat, "value": after(task, repeat)})
            return {"measure": name, "kind": "rate", "before": before, "after": current, "factor": 100, "unit": " points", "sample": "60 pairs, 30 tasks"}

        return {
            "schema_version": "plotarmor.benchmark-result/v1", "benchmark": "saferetry", "benchmark_title": "SafeRetry-Bench",
            "model": "deepseek-1214", "model_title": "DeepSeek V4.1 Flash 1214", "shield": "second",
            "shield_title": "improved Shield, declarations version 1", "product": "`0123456`, Shield `abcdef0`",
            "date": "30 Dec 2026", "spend": "not assessed: billing evidence is missing ledger rows", "limits": "[S]",
            "rows": [row(numbers.UNSAFE, unsafe_after), row(numbers.SUCCESS, success_after)],
        }

    def _root_with(self, result: dict[str, Any]) -> Path:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        path = numbers._result_path(root, "saferetry", "deepseek-1214")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(result), encoding="utf-8")
        return root

    def test_summary_says_fewer_more_or_no_clear_difference(self) -> None:
        better = self._result(lambda task, repeat: 0 if task < 20 else (0 if repeat else 1), lambda task, repeat: 0 if task < 20 else (0 if repeat else 1))
        worse = self._result(lambda task, repeat: 1 if task < 20 else (1 if repeat else 0), lambda task, repeat: 1 if task < 20 else (1 if repeat else 0), baseline=0)
        unclear = self._result(lambda task, repeat: 0 if task < 15 else 1, lambda task, repeat: 0 if task < 15 else 1)
        for row in unclear["rows"]:
            for item in row["before"]:
                if int(item["scenario"].split("-")[1]) >= 15:
                    item["value"] = 0
        for result, words in ((better, ("fewer",)), (worse, ("more",)), (unclear, ("no clear difference",))):
            with self.subTest(words=words):
                self.assertTrue(any(word in numbers.improved_summary(self._root_with(result)) for word in words))

    def test_store_refuses_an_incomplete_run_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            run = root / "run"
            run.mkdir()
            (run / "raw.jsonl").write_text("{}\n", encoding="utf-8")
            code = numbers.main(["store", str(run), "--root", str(root)])
            self.assertEqual(code, 2)
            self.assertFalse(any(root.glob("measurements/**/second-*.json")))

    def test_spend_without_billing_evidence_is_not_assessed(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.jsonl"
            path.write_text(json.dumps({"kind": "reserve", "usd": 1}) + "\n", encoding="utf-8")
            self.assertIn("not assessed", numbers._spend_for_paths([path]))

    def test_public_result_rejects_private_data(self) -> None:
        result = self._result(lambda task, repeat: 0, lambda task, repeat: 0)
        result["messages"] = ["private model text"]
        with self.assertRaisesRegex(ValueError, "model message"):
            numbers._assert_public_result(result)


if __name__ == "__main__":
    unittest.main()
