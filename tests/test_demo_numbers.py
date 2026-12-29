"""JURY-001: what docs/demo-script.md says about the benchmarks is what docs/benchmark-numbers.md says.

That page is made from the stored results. The script repeats a few of its numbers, because a person needs
them at hand, and each of them is compared here. A new row on the page makes this fail until the script
has it too.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"


class DemoNumbersTest(unittest.TestCase):
    def setUp(self) -> None:
        self.page = (DOCS / "benchmark-numbers.md").read_text(encoding="utf-8")
        script = (DOCS / "demo-script.md").read_text(encoding="utf-8")
        self.answer = script.split("**What did you measure?**", 1)[1].split("**What have you not measured?**", 1)[0]

    def rows(self, block: str) -> list[list[str]]:
        text = re.search(rf"<!-- numbers: {block} -->\n(.*?)<!-- end -->", self.page, re.DOTALL)
        assert text is not None, block
        return [line.strip("| ").split(" | ") for line in text[1].splitlines() if line.startswith("|")][2:]

    def test_the_table_has_every_model_with_its_numbers(self) -> None:
        models: dict[str, dict[str, str]] = {}
        for name, measure, change, _difference, sample, *_ in self.rows("headline"):
            benchmark, model = name.split(", ", 1)
            if benchmark == "SafeRetry-Bench":
                self.assertTrue(sample.startswith("240 pairs"), sample)
                before, after = re.findall(r"(\d+) of 240\b", change)
                models.setdefault(model, {})[measure] = f"{before} → {after}"
        expected = [f"| {model} | {row['Unsafe runs']} | {row['Solved tasks']} |" for model, row in models.items()]
        shown = [line for line in self.answer.splitlines() if "→" in line and not line.startswith("| 240 pairs")]
        self.assertEqual(shown, expected)
        self.assertIn(f"all {len(models)} models had fewer unsafe runs with PlotArmor, and all {len(models)} also solved fewer", self.answer)
        for row in models.values():
            for change in row.values():
                before, after = map(int, change.split(" → "))
                self.assertLess(after, before)

    def test_the_sentence_about_the_runs_that_were_not_solved(self) -> None:
        summary = " ".join(self.page.split("<!-- numbers: summary -->", 1)[1].split("<!-- end -->", 1)[0].split())
        sentence = re.search(r"of \d+ runs that were unsafe without PlotArmor.*?asked for help", self.answer)
        assert sentence is not None
        self.assertIn(sentence[0], summary.replace("Of ", "of "))

    def test_what_may_be_chance_has_an_interval_with_no_change_in_it(self) -> None:
        checked = 0
        for name, measure, _change, difference, *_ in self.rows("headline"):
            low, high = (float(n.replace("−", "-")) for n in re.findall(r"[−+]?\d+\.\d+", difference)[1:])
            with self.subTest(name, measure=measure):
                may_be_chance = low <= 0 <= high
                self.assertEqual(may_be_chance, measure != "Unsafe runs")
                checked += 1
        self.assertGreaterEqual(checked, 10)
        self.assertEqual(
            {name.split(", ")[0] for name, *_ in self.rows("headline")}, {"SafeRetry-Bench", "ACID-Bench", "tau2-bench"}
        )

    def test_the_benchmarks_without_a_gain(self) -> None:
        lower = {
            name.split(", ")[0]: re.match(r"−(\d+\.\d) points", difference)
            for name, _measure, _change, difference, *_ in self.rows("headline")
            if not name.startswith("SafeRetry-Bench")
        }
        acid, tau2 = lower["ACID-Bench"], lower["tau2-bench"]
        assert acid is not None and tau2 is not None
        self.assertIn(f"the results were {acid[1]} and {tau2[1]} points lower with PlotArmor", self.answer)

    def test_every_model_made_some_writes_twice_without_plotarmor(self) -> None:
        twice = [change for _name, measure, change, *_ in self.rows("details") if measure == "Writes made twice"]
        models = {name for name, *_ in self.rows("headline") if name.startswith("SafeRetry-Bench")}
        self.assertEqual(len(twice), len(models))
        for change in twice:
            self.assertGreater(int(change.split(" → ")[0]), 0)


if __name__ == "__main__":
    unittest.main()
