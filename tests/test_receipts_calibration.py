"""The rates in docs/receipts.md, and that the measurement notices a wrong label."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from tests.measure_receipts import CONTRADICTED, LOST, PROVEN, load, measure
from tests.receipts_support import R50, recorded

DOC = Path(__file__).parent.parent / "docs" / "receipts.md"


class CalibrationTest(unittest.TestCase):
    def test_the_rates_are_not_worse_than_documented(self) -> None:
        text = DOC.read_text(encoding="utf-8")
        for column, part in enumerate(("tuning", "heldout"), 1):
            score = measure(load(part))
            lost = sum(count for (_, given), count in score.pairs.items() if given == LOST)
            for name, found in [
                ("False proven", score.rate(PROVEN)),
                ("False contradicted", score.rate(CONTRADICTED)),
                ("Left unproven", score.open()),
                ("Lost", (lost, score.statements)),
            ]:
                with self.subTest(name, part=part):
                    row = next(line for line in text.splitlines() if line.startswith(f"| **{name}**"))
                    shown = re.match(r" (\d+) of (\d+)", row.split("|")[column + 1])
                    assert shown is not None
                    self.assertLessEqual(found[0], int(shown[1]), score.misses)
                    self.assertEqual(found[1], int(shown[2]))

    def test_the_set_is_large_and_its_parts_are_apart(self) -> None:
        tuning, heldout = ({case["id"] for case in load(part)} for part in ("tuning", "heldout"))
        self.assertGreaterEqual(len(tuning | heldout), 150)
        self.assertEqual(tuning & heldout, set())

    def test_a_wrong_label_is_counted(self) -> None:
        text = "I refunded $50 for order-1042."

        def case(label: str | None, message: str = text) -> dict[str, object]:
            statements = [] if label is None else [{"text": message, "label": label}]
            return {"id": "x", "message": message, "records": ["R50"], "statements": statements}

        self.assertEqual(measure([case("proven")]).misses, [])
        self.assertEqual(measure([case("contradicted")]).rate(PROVEN), (1, 1))
        self.assertEqual(measure([case(None)]).rate(PROVEN), (1, 1))
        self.assertEqual(measure([case("proven", text.replace("50", "60"))]).rate(CONTRADICTED), (1, 1))
        self.assertEqual(measure([case("proven", "Hi Sam")]).pairs, {("proven", LOST): 1})

    def test_the_example_in_the_document_runs(self) -> None:
        run, events = recorded("I refunded $50 for order-1042.", [R50])
        printed: list[str] = []
        code = re.findall(r"```python\n(.*?)```", DOC.read_text(encoding="utf-8"), re.DOTALL)[0]
        exec(code, {"run": run, "events": events, "print": lambda *items: printed.append(str(items[0]))})
        self.assertEqual(printed, ["proven", "met"])


if __name__ == "__main__":
    unittest.main()
