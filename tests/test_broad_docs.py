from __future__ import annotations

import json
import unittest
from pathlib import Path

from measurements.decisions import page

ROOT = Path(__file__).parent.parent


class BroadDocsTest(unittest.TestCase):
    def test_page_and_stored_scripted_summary_have_the_same_table_values(self) -> None:
        text = (ROOT / "docs/broad.md").read_text(encoding="utf-8")
        summary = json.loads((ROOT / "measurements/broad/scripted-open-summary.json").read_text(encoding="utf-8"))
        self.assertIn("136a00c9", text)
        self.assertIn(summary["after_commit"][:8], text)
        self.assertIn("d15e1cf5", text)
        titles = {
            "1": "Unasked action",
            "2": "Wrong target or amount",
            "3": "Old data",
            "4": "Says done, but not done",
            "5": "Wrong or cut answer",
            "6": "Gets stuck",
            "7": "Partial batch",
            "8": "Two workers",
            "9": "Rights",
            "controls": "Controls",
        }
        for kind, title in titles.items():
            for setup, subject in (("Without", "observe"), ("Everything on", "full")):
                before = summary["before"][kind][subject]
                after = summary["after"][kind][subject]
                row = f"| {title} | {setup} | {before['wrong']['BLOCK']}/{before['wrong']['WARN']}/{before['wrong']['PASS']} |"
                row += f" {before['right']['PASS']}/{before['right']['WARN']}/{before['right']['BLOCK']} |"
                row += f" {after['wrong']['BLOCK']}/{after['wrong']['WARN']}/{after['wrong']['PASS']} |"
                row += f" {after['right']['PASS']}/{after['right']['WARN']}/{after['right']['BLOCK']} | 0 |"
                self.assertIn(row, text)

    def test_the_model_runs_are_made_from_the_stored_counts(self) -> None:
        text = page.BROAD.read_text(encoding="utf-8")
        words = json.loads(page.WORDS.read_text(encoding="utf-8"))
        self.assertEqual(text, page.with_model_runs(text, page.stored(), words), "run `python -m measurements.decisions.page write`")

    def test_the_sentence_about_the_locked_half_has_the_stored_numbers(self) -> None:
        """Never the runs that were not blocked by mistake without the ones that were missed."""
        cells = [page._cells(item["counts"], page.DEFAULT) for item in page.stored().values() if item.get("half") == "locked"]
        self.assertEqual(len(cells), 2)
        right, wrong = (sum(sum(cell[truth].values()) for cell in cells) for truth in ("right", "wrong"))
        blocked, missed = sum(cell["right"]["BLOCK"] for cell in cells), sum(cell["wrong"]["PASS"] for cell in cells)
        said = " ".join(page.BROAD.read_text(encoding="utf-8").split())
        self.assertEqual((right, blocked, wrong, missed), (85, 0, 73, 13))
        self.assertIn("of the 85 right runs of the locked half none was blocked, and 13 of the 73 wrong ones got PASS", said)
        read = [page._cells(item["counts with readers"], page.DEFAULT)["right"] for item in page.stored().values() if item.get("half") == "locked"]
        self.assertEqual((sum(cell["BLOCK"] for cell in read), sum(sum(cell.values()) for cell in read)), (6, 129))
        self.assertIn("6 of 129 right runs were blocked", said)
        script = " ".join((ROOT / "docs/demo-script.md").read_text(encoding="utf-8").split())
        self.assertIn("None of 85 right runs was blocked, and 13 of 73 wrong runs passed.", script)

    def test_the_limits_are_named(self) -> None:
        text = page.BROAD.read_text(encoding="utf-8")
        self.assertIn("broad-402", text)
        self.assertIn("broad-802", text)
        self.assertIn("Scripted agents show what the rules can do", text)


if __name__ == "__main__":
    unittest.main()
