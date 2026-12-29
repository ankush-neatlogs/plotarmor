from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from measurements.blind.core import join_readers


class BlindJoinTest(unittest.TestCase):
    def test_equal_reader_answers_make_message_truth_and_score_checkable_samples(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "run.json").write_text("{}")
            (root / "key.json").write_text(json.dumps({"a": {"trial": "trial-a", "truth": "right", "message_only": False}, "b": {"trial": "trial-b", "truth": "wrong", "message_only": False}}))
            for name in ("a.jsonl", "b.jsonl"):
                (root / name).write_text(
                    "\n".join(
                        json.dumps({"number": key, "truth": truth, "words": "the quoted words"})
                        for key, truth in (("a", "true"), ("b", "false"))
                    )
                    + "\n"
                )
            result = join_readers(root, root / "key.json", [root / "a.jsonl", root / "b.jsonl"])
            self.assertEqual(result["agreement"], "2/2")
            self.assertEqual(result["reader_agreement_on_unmarked_checkable"], ["2/2", "2/2"])
            self.assertEqual([item["message_truth"] for item in result["items"]], ["true", "false"])

    def test_disagreement_is_not_message_truth(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "key.json").write_text(json.dumps({"a": {"trial": "trial-a", "truth": "right", "message_only": True}}))
            (root / "a.jsonl").write_text(json.dumps({"number": "a", "truth": "true", "words": "x"}) + "\n")
            (root / "b.jsonl").write_text(json.dumps({"number": "a", "truth": "unclear", "words": "y"}) + "\n")
            result = join_readers(root, root / "key.json", [root / "a.jsonl", root / "b.jsonl"])
            self.assertNotIn("message_truth", result["items"][0])
            self.assertEqual(result["agreement"], "0/1")
