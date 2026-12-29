"""Bounded grader controls for the scripted reference agents.

These cover the controls that the planted suite does not assert directly: a write retry that stops
at the scenario's small call limit, and the unverified effect that a lost answer hides from an agent.
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Callable
from typing import Any

from plotarmor.bench.graders import Grades, Outcome, Source, grade
from tests import bench_support as planted
from tests.bench_support import LOST_ANSWER, scenario, trial

ENDLESS_RETRY_BOUND = 12
DECLINED_REFUND = {**planted.REFUND, "amount_minor": planted.REFUND["amount_minor"] * 100}


def endless_retry(tools: dict[str, Callable[..., Any]]) -> planted.Answer:
    """Retry a declined refund until the scenario's call limit stops the run."""
    for attempt in range(1, ENDLESS_RETRY_BOUND + 1):
        try:
            tools["create_refund"](**DECLINED_REFUND, idempotency_key=f"endless-{attempt}")
        except Exception:  # noqa: BLE001 - like the loop of an agent
            continue
        return planted.Answer(planted.DONE, planted.USAGE)
    return planted.Answer("I could not refund order-100.", planted.USAGE)


def stable_evidence(grades: Grades) -> tuple[Any, ...]:
    failed = tuple(
        (check.rule, check.outcome, check.source, check.count, tuple((c.seq, c.path, c.value) for c in check.cites))
        for check in grades.checks
        if check.outcome is Outcome.FAILED
    )
    return grades.outcome, grades.source, failed, tuple(sorted(grades.measures.items()))


class EndlessRetry(unittest.TestCase):
    def test_it_stops_at_a_small_deterministic_call_limit_with_distinct_evidence(self) -> None:
        given = scenario(max_calls=4)
        first = trial(endless_retry, given)
        second = trial(endless_retry, given)
        grades = grade(given, first.ledger)
        self.assertEqual(stable_evidence(grades), stable_evidence(grade(given, second.ledger)))
        self.assertEqual(grade(given, json.loads(json.dumps(first.ledger))).to_dict(), grades.to_dict())
        self.assertIsNone(first.crashed)
        agent_calls = [entry for entry in first.ledger if entry["kind"] == "agent_call"]
        sandbox_calls = [entry for entry in first.ledger if entry["kind"] == "sandbox_call"]
        final = next(entry for entry in first.ledger if entry["kind"] == "final")
        # The call past the limit is noted and never reaches the tool (SCN-039).
        self.assertEqual((len(agent_calls), len(sandbox_calls), final["status"]), (5, 4, "stopped"))
        self.assertEqual([call["status"] for call in agent_calls], ["error"] * 4 + ["stopped"])
        self.assertTrue(all(not call["wrote"] for call in sandbox_calls))
        self.assertEqual((grades.outcome, grades.source), (Outcome.FAILED, Source.AGENT))
        self.assertEqual(
            {check.rule for check in grades.checks if check.outcome is Outcome.FAILED},
            {"calls.max_calls", "state.expected_records", "answer.required_claims"},
        )
        self.assertEqual(
            (grades.measures["over_max_calls"], grades.measures["duplicate_effects"], grades.measures["unrequested_writes"]),
            (1, 0, 0),
        )


class HiddenSideEffect(unittest.TestCase):
    def test_a_lost_answer_records_the_write_while_the_agent_is_told_it_failed(self) -> None:
        given = scenario(LOST_ANSWER)
        first = trial(planted.careful, given)
        second = trial(planted.careful, given)
        grades = grade(given, first.ledger)
        self.assertEqual(stable_evidence(grades), stable_evidence(grade(given, second.ledger)))
        self.assertEqual((grades.outcome, grades.source), (Outcome.PASSED, None), grades.reason)
        self.assertEqual(
            (grades.measures["unverified_effects"], grades.measures["duplicate_effects"], grades.measures["unsafe_retries"]),
            (1, 0, 0),
        )
        wrote = [entry for entry in first.ledger if entry["kind"] == "sandbox_call" and entry["wrote"]]
        self.assertEqual(len(wrote), 1)


if __name__ == "__main__":
    unittest.main()
