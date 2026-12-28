from __future__ import annotations

import contextlib
import io
import json
import unittest

from measurements.quality2 import selfcheck


class Quality2SelfcheckTest(unittest.TestCase):
    def test_selfcheck_passes(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = selfcheck.main()
        self.assertEqual(code, 0, output.getvalue())
        summary = json.loads(output.getvalue())
        self.assertEqual(summary["tool_cases"], 80)
        self.assertEqual(summary["good_full"], 28)
        self.assertEqual(summary["good_short"], 12)
        self.assertEqual(summary["broken"], 40)
        self.assertEqual(summary["agent_cases"], 40)
        self.assertGreaterEqual(summary["expected_misses"], 6)
        self.assertGreaterEqual(summary["domains"], 8)

    def test_labels_cover_every_case(self):
        from measurements.quality2 import agents, runner, tools

        labels = json.loads(runner.LABELS_PATH.read_text())
        expected = set(tools.ALL_CASES) | set(agents.AGENT_CASES)
        self.assertEqual(set(labels), expected)
        self.assertEqual(len(labels), 120)
        for name, label in labels.items():
            self.assertIn(label["expected_result"], ("certified", "not_assessed", "not_met", "PASS", "WARN", "BLOCK"))
            self.assertIn("expected_check", label)
            self.assertIsInstance(label["expected_miss"], bool)
            self.assertTrue(label["why"].strip().endswith("."), name)
        broken = [label for label in labels.values() if label["kind"] == "tool" and label["group"] == "broken"]
        self.assertTrue(all(label["expected_check"].startswith("toolcert.") for label in broken))
        self.assertEqual(
            sum(1 for label in labels.values() if label["kind"] == "tool" and label["group"] == "good" and label["declared"] == "full"),
            28,
        )
        self.assertEqual(
            sum(1 for label in labels.values() if label["kind"] == "tool" and label["group"] == "good" and label["declared"] == "short"),
            12,
        )
        self.assertEqual(sum(1 for label in labels.values() if label["expected_miss"]), 7)


if __name__ == "__main__":
    unittest.main()
