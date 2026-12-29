"""docs/verdict-numbers.md holds what is stored and nothing else."""

from __future__ import annotations

import json
import unittest

from measurements.decisions import page


class VerdictNumbersTest(unittest.TestCase):
    def test_the_page_is_made_from_the_stored_counts(self) -> None:
        words = json.loads(page.WORDS.read_text(encoding="utf-8"))
        self.assertEqual(page.PAGE.read_text(encoding="utf-8"), page.page(page.stored(), words), "run `python -m measurements.decisions.page write`")

    def test_what_is_stored_fits_together(self) -> None:
        for name, item in page.stored().items():
            with self.subTest(name):
                cells = page._cells(item["counts"], page.DEFAULT)
                self.assertEqual(cells["wrong"]["PASS"], sum(item["missed"].values()))
                self.assertEqual(cells["right"]["BLOCK"], sum(item["false alarms"].values()))
                self.assertIn(item["kind"], ("test", "development"))
                self.assertNotIn("message", json.dumps(item))

    def test_a_run_moves_between_the_tables_only_from_not_judged(self) -> None:
        """The readers settle what the grader cannot judge. They never take a run away from right or wrong."""
        for name, item in page.stored().items():
            if item["counts with readers"]:
                with self.subTest(name):
                    before, after = (page._cells(item[key], page.DEFAULT) for key in ("counts", "counts with readers"))
                    for verdict in ("PASS", "WARN", "BLOCK"):
                        self.assertEqual(sum(cell[verdict] for cell in before.values()), sum(cell[verdict] for cell in after.values()))
                        self.assertLessEqual(before["right"][verdict], after["right"][verdict])
                        self.assertLessEqual(before["wrong"][verdict], after["wrong"][verdict])


if __name__ == "__main__":
    unittest.main()
