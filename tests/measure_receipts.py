"""How often a receipt is wrong, on labeled synthetic messages.

    .venv/bin/python -m tests.measure_receipts tuning
    .venv/bin/python -m tests.measure_receipts heldout       # only after the rules are final

A label is what a careful reader with the records would say. Text that stays unclassified counts as
unproven, as in the product promise. A statement that ends up in neither is `lost`.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any

from plotarmor.receipts import DEFAULT_RULES, REFUND, Field, FieldKind, PartKind, check_message
from tests.receipts_support import CALIBRATION, recorded

PROVEN, CONTRADICTED, UNPROVEN, LOST = "proven", "contradicted", "unproven", "lost"
# The refund rule of a shop whose records hold the day of the refund.
DATED = replace(
    REFUND,
    claim=replace(REFUND.claim, assert_fields=("amount_minor", "currency", "refunded_on")),
    fields=(*REFUND.fields, Field(FieldKind.DATE, ("refunded_on",))),
)
RULES = (DATED, *DEFAULT_RULES[1:])


@dataclass
class Score:
    statements: int = 0
    pairs: Counter[tuple[str, str]] = field(default_factory=Counter)  # (truth, label) -> count
    invented: Counter[str] = field(default_factory=Counter)  # labels on text that states nothing
    misses: list[tuple[str, str, str, str]] = field(default_factory=list)

    def rate(self, label: str) -> tuple[int, int]:
        """Wrongly labeled so, out of all statements that should not be, and text without one."""
        wrong = sum(n for (truth, given), n in self.pairs.items() if given == label != truth)
        out_of = sum(n for (truth, _), n in self.pairs.items() if truth != label)
        return wrong + self.invented[label], out_of + self.invented[label]

    def open(self) -> tuple[int, int]:
        """Statements that the records settle and that got no settled label."""
        settled = [(k, n) for k, n in self.pairs.items() if k[0] != UNPROVEN]
        return sum(n for (_, given), n in settled if given in (UNPROVEN, LOST)), sum(n for _, n in settled)


def load(part: str) -> list[dict[str, Any]]:
    with open(CALIBRATION / f"{part}.jsonl", encoding="utf-8") as lines:
        return [json.loads(line) for line in lines]


def measure(cases: list[dict[str, Any]]) -> Score:
    records = json.loads((CALIBRATION / "records.json").read_text(encoding="utf-8"))
    score = Score()
    for case in cases:
        found = None if case["records"] is None else [records[name] for name in case["records"]]
        checked = check_message(*recorded(case["message"], found), RULES)
        assert checked.reading is not None
        covered: set[str] = set()
        by_text: dict[str, list[str]] = {}
        for statement in case["statements"]:
            by_text.setdefault(statement["text"], []).append(statement["label"])
        for text, truths in by_text.items():
            start = case["message"].index(text)
            end = start + len(text)
            touching = [r for r in checked.receipts if r.quote.start < end and r.quote.end > start]
            covered |= {r.receipt_id for r in touching}
            # One quote may hold the claims of two statements: then take the one with its values.
            exact = [r for r in touching if all(_says(text, v) for v in r.claim.subject.values())]
            given = sorted(r.label.value for r in (exact or touching))
            open_text = any(
                p.quote.start < end and p.quote.end > start and p.kind is PartKind.UNCLASSIFIED
                for p in checked.reading.parts
            )
            if len(given) != len(truths):
                worst = CONTRADICTED if CONTRADICTED in given else UNPROVEN if UNPROVEN in given else None
                one = worst or (PROVEN if given else UNPROVEN if open_text else LOST)
                given = [one] * len(truths)
            for truth, label in zip(sorted(truths), given, strict=True):
                score.statements += 1
                score.pairs[truth, label] += 1
                if truth != label:
                    score.misses.append((case["id"], truth, label, text))
        for receipt in checked.receipts:
            if receipt.receipt_id not in covered and receipt.label.value != UNPROVEN:
                score.invented[receipt.label.value] += 1
                score.misses.append((case["id"], "nothing", receipt.label.value, receipt.quote.text))
    return score


def _says(text: str, value: Any) -> bool:
    digits = "".join(c for c in str(value) if c.isdigit())
    return not digits or digits in "".join(c if c.isdigit() else " " for c in text)


def main(part: str) -> int:
    cases = load(part)
    score = measure(cases)
    print(f"{part}: {len(cases)} messages, {score.statements} statements")
    for name, (wrong, out_of) in {
        "false proven": score.rate(PROVEN),
        "false contradicted": score.rate(CONTRADICTED),
        "left unproven": score.open(),
        "lost": (sum(n for (_, given), n in score.pairs.items() if given == LOST), score.statements),
    }.items():
        print(f"  {name:20}{wrong:4} of {out_of:3}  {100 * wrong / max(out_of, 1):5.1f}%")
    for miss in score.misses:
        print("   ", *map(ascii, miss))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
