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
        self.assertEqual(len(counts), 8)
        for count in counts:
            with self.subTest(count):
                self.assertIn(count, self.headline)
        self.assertIn("PlotArmor held nothing back in any of the 712 conversations", self.headline)

    def test_the_questions_of_the_jury_have_an_answer(self) -> None:
        for question in ("What have you not measured?", "Is looking before a retry new?", "How is this different from observability?", "Does an AI decide the verdict?"):
            with self.subTest(question):
                self.assertIn(f"**{question}**", self.script)

    def test_the_demo_script_has_no_old_benchmark_table(self) -> None:
        self.assertNotIn("| DeepSeek", self.script)
        self.assertNotIn("| Claude", self.script)
        self.assertNotIn("all 4 models", self.script)


if __name__ == "__main__":
    unittest.main()
