from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from measurements.decisions import ANSWERS
from measurements.decisions.__main__ import _answer_for, _bundles, _request, rehearse, score

FULL = Path.home() / ".t3/scratch/plotarmor-external/full-product/haiku"


class DecisionMeasurementTest(unittest.TestCase):
    def test_rehearse_uses_retries_and_passes_all_cases(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(rehearse(), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["stored_runs"], 12)
        self.assertEqual(result["passed"], 12)
        self.assertGreater(result["http_calls"], 12)

    def test_score_has_owner_modes_and_model_only_detail(self) -> None:
        bundle = _bundles(FULL, ("full",))[0]
        request, _, _ = _request(bundle)
        with tempfile.TemporaryDirectory() as folder:
            decisions = Path(folder)
            (decisions / ANSWERS).write_text(
                json.dumps(
                    {
                        "bundle": str(bundle),
                        "input_sha256": request.digest(),
                        "output": _answer_for(request).to_dict(),
                    }
                )
                + "\n"
            )
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(score(FULL, decisions, None, json_output=True), 0)
            report = json.loads(output.getvalue())
        self.assertIn("owner_list", report["setups"])
        self.assertIn("no_owner_list", report["setups"])
        self.assertIn("decisions_warn", report["setups"]["owner_list"])
        self.assertIn("decisions_block", report["setups"]["owner_list"])
        self.assertEqual(set(report["confidence_limits"]), {"0.90", "0.95", "0.99"})

    def test_ask_resumes_without_repeating_a_stored_bundle(self) -> None:
        source = _bundles(FULL, ("full",))[0]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "bench" / "trials" / "one"
            target.parent.mkdir(parents=True)
            shutil.copytree(source, target)
            (root / "bench" / "runs.jsonl").write_text(json.dumps({"bundle": "trials/one", "subject": "full"}) + "\n")

            class FakeDecision:
                model = "gemini-decision-2"

                def __init__(self, **_: object) -> None:
                    pass

                def decide(self, request: object):
                    return _answer_for(request)  # type: ignore[arg-type]

            from measurements.decisions.__main__ import ask

            with patch("measurements.decisions.__main__.GeminiDecision", FakeDecision):
                self.assertEqual(ask(root, root / "decisions", 1, owner_list=True, jobs=4), 0)
                summary = json.loads((root / "decisions" / "summary.json").read_text())
                self.assertEqual(summary["answers_stored"], 1)
                self.assertEqual(ask(root, root / "decisions", 1, owner_list=True, jobs=4), 0)
                summary = json.loads((root / "decisions" / "summary.json").read_text())
                self.assertEqual(summary["answers_stored"], 0)

        with self.assertRaises(ValueError):
            _bundles(Path("/tmp/full-product/deepseek-1214"))


if __name__ == "__main__":
    unittest.main()
