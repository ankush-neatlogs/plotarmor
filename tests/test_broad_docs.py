from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent


class BroadDocsTest(unittest.TestCase):
    def test_page_and_stored_scripted_summary_have_the_same_table_values(self) -> None:
        page = (ROOT / "docs/broad.md").read_text(encoding="utf-8")
        summary = json.loads((ROOT / "measurements/broad/scripted-open-summary.json").read_text(encoding="utf-8"))
        self.assertIn("136a00c9", page)
        self.assertIn(summary["after_commit"][:8], page)
        self.assertIn("d15e1cf5", page)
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
                self.assertIn(row, page)

    def test_future_tables_do_not_claim_results(self) -> None:
        page = (ROOT / "docs/broad.md").read_text(encoding="utf-8")
        self.assertEqual(page.count("Not run yet."), 2)
        self.assertIn("broad-402", page)
        self.assertIn("broad-802", page)
        self.assertIn("Scripted agents show what the rules can do", page)


if __name__ == "__main__":
    unittest.main()
