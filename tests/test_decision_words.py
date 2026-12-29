from __future__ import annotations

import unittest

from plotarmor.ingest.otel import _result_status
from plotarmor.schema import Decision, ResultStatus
from plotarmor.service.observe import _LABELS
from plotarmor.words import decision_words


class DecisionWordsTest(unittest.TestCase):
    def test_every_decision_has_python_words_and_metric_label(self) -> None:
        for decision in Decision:
            with self.subTest(decision=decision):
                self.assertTrue(decision_words(decision))
                self.assertIn(decision.value, _LABELS["plotarmor.shield.decisions"]["decision"])

    def test_otel_import_recognizes_each_refusal_code(self) -> None:
        refusal_codes = {
            Decision.REFUSE_CONFLICT,
            Decision.REFUSE_UNCERTAIN,
            Decision.REFUSE_DONE,
            Decision.REFUSE_LIMIT,
            Decision.REFUSE_NOT_REQUESTED,
            Decision.REFUSE_TOOL,
            Decision.REQUESTS_UNKNOWN,
            Decision.SHIELD_FAILED,
        }
        for decision in refusal_codes:
            with self.subTest(decision=decision):
                self.assertIs(_result_status(True, decision.value), ResultStatus.REFUSED)
