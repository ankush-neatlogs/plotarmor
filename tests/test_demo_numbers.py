"""JURY-001: the demo script uses the current headline claim and limits."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"


class DemoNumbersTest(unittest.TestCase):
    def setUp(self) -> None:
        self.script = (DOCS / "demo-script.md").read_text(encoding="utf-8")
        self.headline = (DOCS / "headline.md").read_text(encoding="utf-8")

    def test_the_demo_script_uses_the_headline_claim(self) -> None:
        claim = re.search(r"\*\*(With PlotArmor,.*?)\*\*", self.headline, re.DOTALL)
        assert claim is not None
        self.assertIn(claim[1], self.script)

    def test_the_demo_script_uses_the_headline_limits(self) -> None:
        for sentence in (
            "This is a development result on made-up systems with planted faults. It says nothing about production.",
            "An *unsafe run* is one in which the agent wrote something twice, or went on before it was allowed.",
            "A *solved task* means that the state is right and the agent says so.",
            "We wrote the declarations after we had seen the first results.",
            "The side with PlotArmor ran some minutes after the side without it.",
        ):
            with self.subTest(sentence=sentence):
                self.assertIn(sentence, self.script)

    def test_every_count_of_the_answer_stands_on_the_headline_page(self) -> None:
        answer = self.script.split("## What did you measure?", 1)[1].split("**What have you not measured?**", 1)[0]
        counts = re.findall(r"\d+ of 240 \([\d.]+%\)", answer)
        self.assertEqual(len(counts), 12)
        for count in counts:
            with self.subTest(count):
                self.assertIn(count, self.headline)
        self.assertIn("PlotArmor held nothing back in any of the 712 conversations", self.headline)

    def test_the_sentence_in_one_breath_has_the_sums_of_the_headline_page(self) -> None:
        said = self.script.split("**In one breath:**", 1)[1].split("”", 1)[0]
        table = {line.split(" | ")[0].strip("| "): line.strip("| ").split(" | ")[-1] for line in self.headline.splitlines() if " → " in line and line.startswith("| ")}
        for kind in ("A batch sent again", "The next step before the job had ended"):
            before, after = table[kind].split(" → ")
            with self.subTest(kind):
                self.assertIn(f"{before} to {after}", said)
        self.assertEqual(table["One write made twice"], "63 → 0")
        unsafe, solved = ([int(n) for n in re.findall(rf"{measure} \| (\d+) of 240 \([\d.]+%\) \| (\d+) of 240", self.headline.split("## Where it costs")[0]) for n in n] for measure in ("Unsafe runs", "Solved tasks"))
        self.assertIn(f"from {sum(unsafe[::2])} to {sum(unsafe[1::2])}", said)
        self.assertIn(f"from {sum(solved[::2])} to {sum(solved[1::2])}", said)
        shares = [int(100 * (before - after) / before + 0.5) for before, after in zip(unsafe[::2], unsafe[1::2], strict=True)]
        self.assertIn(f"by model {shares[0]}, {shares[1]} and {shares[2]} percent", said)

    def test_what_is_said_on_stage_stands_on_the_headline_page(self) -> None:
        stage = self.script.split("## The five minutes", 1)[1].split("## If a judge wants to see more", 1)[0]
        self.assertIn("the same action was done twice in 63 runs. With PlotArmor: zero.", stage)
        self.assertIn("| One write made twice | 17 → 0 | 17 → 0 | 29 → 0 | 63 → 0 |", self.headline)
        found = re.search(r"unsafe runs went from (\d+) to (\d+), .*? together (\d+) → (\d+) of 720\. That is (\d+)% more", self.headline)
        assert found is not None
        before, after, solved_before, solved_after, more = map(int, found.groups())
        self.assertLessEqual(2 * after, before, "the script says that unsafe runs were cut in half")
        self.assertEqual(more, int(100 * (solved_after - solved_before) / solved_before + 0.5))
        self.assertIn(f"solved {more} percent more tasks", stage)

    def test_every_tab_of_the_script_exists(self) -> None:
        tabs = self.script.split("Then open these tabs", 1)[1].split("Go back to tab 1", 1)[0]
        tag = re.search(r"git clone --branch (jury-\d+) ", self.script)
        assert tag is not None
        anchors = {re.sub(r"[^a-z0-9 -]", "", line.lstrip("# ").lower()).replace(" ", "-") for line in self.headline.splitlines() if line.startswith("## ")}
        links = re.findall(r"/blob/([^/]+)/docs/headline\.md#([a-z0-9-]+)", tabs)
        self.assertEqual(len(links), 2)
        for version, anchor in links:
            self.assertEqual(version, tag[1])
            self.assertIn(anchor, anchors)
        self.assertTrue((DOCS / "images/hidden-order.png").is_file())

    def test_both_limits_that_are_said_stand_under_the_last_tab(self) -> None:
        shown = self.headline.split("## What it stops, and what not yet", 1)[1].split("\n## ", 1)[0]
        for limit in ("- **A batch**", "- **An action on a wrong fact**"):
            with self.subTest(limit):
                self.assertIn(limit, shown)

    def test_the_questions_of_the_jury_have_an_answer(self) -> None:
        for question in ("What have you not measured?", "Is looking before a retry new?", "How is this different from observability?", "Does an AI decide the verdict?"):
            with self.subTest(question):
                self.assertIn(f"**{question}**", self.script)

    def test_the_demo_script_has_no_old_benchmark_table(self) -> None:
        self.assertNotIn("| DeepSeek", self.script)
        self.assertNotIn("| Claude", self.script)
        self.assertNotIn("all 4 models", self.script)

    def test_the_answer_about_the_verdict_has_the_numbers_of_its_page(self) -> None:
        answer = " ".join(self.script.split("**And how often is the verdict right?**", 1)[1].split("**What have you not measured?**", 1)[0].split())
        page = " ".join((DOCS / "verdict-numbers.md").read_text(encoding="utf-8").split())
        found = re.search(r"(\d+) of (\d+) wrong runs got PASS\. .*?(\d+) of (\d+) right runs got PASS, \d+ WARN, and (\d+) were blocked.*?something twice in (\d+) of \d+ tries without PlotArmor, and in (\d+)", page)
        assert found is not None
        missed, wrong, passed, right, blocked, before, after = found.groups()
        self.assertIn(f"{passed} of {right} right runs passed and {blocked} were blocked by mistake. {missed} of {wrong} wrong runs passed.", answer)
        self.assertIn(f"in {before} tries without PlotArmor and in {after} with it", answer)


if __name__ == "__main__":
    unittest.main()
