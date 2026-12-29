"""The counts come from the recorded events and from nothing else."""

from __future__ import annotations

import unittest
from dataclasses import replace
from typing import Any

from plotarmor.schema import (
    AgentVersion,
    Decision,
    Event,
    Mode,
    Payload,
    Plane,
    RunContext,
    RunEnded,
    RunOutcome,
    RunStarted,
    ShieldDecision,
    ToolCall,
)
from plotarmor.shield import DecisionCount, shield_metrics


def run(org: str, run_id: str, *bodies: Any, ended: bool = True, lost: int = 0) -> list[Event]:
    context = RunContext(org, "project-1", run_id, AgentVersion("a", "1"), Plane.BUILD, Mode.GUARD)
    all_of_it = [RunStarted(context, ()), *bodies]
    if ended:
        all_of_it.append(RunEnded(RunOutcome.COMPLETED, lost))
    return [Event(org, "project-1", run_id, seq, 0, body) for seq, body in enumerate(all_of_it, 1)]


def call(call_id: str, tool: str = "create_refund") -> ToolCall:
    return ToolCall(call_id, tool, "1", Payload.of({}))


def decided(call_id: str, decision: Decision, enforced: bool = True) -> ShieldDecision:
    return ShieldDecision(call_id, decision, enforced, "why", "a" * 64, 1)


class MetricsTest(unittest.TestCase):
    def test_counts_by_tenant_tool_and_kind(self) -> None:
        run_, replay = Decision.RUN, Decision.REPLAY
        first = run("org-1", "run-1", call("1"), decided("1", run_), call("2"), decided("2", replay))
        # The same run and call ids at another tenant are other calls.
        other = run("org-2", "run-1", call("1", "send_email"), decided("1", replay, enforced=False))
        second = run("org-1", "run-2", call("1"), decided("1", replay))
        mixed = [
            event
            for three in zip(first, other + first[-2:], second + first[-2:], strict=False)
            for event in three
        ]
        metrics = shield_metrics([*first, *other, *second])
        self.assertEqual(
            metrics.decisions,
            (
                DecisionCount("org-1", "project-1", "create_refund", replay, True, 2),
                DecisionCount("org-1", "project-1", "create_refund", run_, True, 1),
                DecisionCount("org-2", "project-1", "send_email", replay, False, 1),
            ),
        )
        self.assertEqual((metrics.runs, metrics.open_runs, metrics.lost_events), (3, 0, 0))
        self.assertEqual(shield_metrics(mixed).runs, 3)

    def test_a_claim_that_was_made_again_counts_once(self) -> None:
        again = replace(decided("1", Decision.RUN), attempt=2)
        metrics = shield_metrics(run("org-1", "run-1", call("1"), decided("1", Decision.RUN), again))
        self.assertEqual([count.count for count in metrics.decisions], [1])

    def test_batch_items_count_as_separate_decisions(self) -> None:
        one = decided("1", Decision.RUN)
        two = replace(one, action_key="b" * 64, slot=1)
        metrics = shield_metrics(run("org-1", "run-1", call("1"), one, two))
        self.assertEqual(sum(item.count for item in metrics.decisions), 2)

    def test_says_when_the_record_is_incomplete(self) -> None:
        events = run("org-1", "run-1", decided("1", Decision.RUN), lost=1)
        metrics = shield_metrics([*events, *run("org-1", "run-2", ended=False)])
        self.assertEqual((metrics.runs, metrics.open_runs, metrics.lost_events), (2, 1, 1))
        self.assertIsNone(metrics.decisions[0].tool)  # its tool_call was lost, and it still counts

        metrics = shield_metrics([*events, *run("org-1", "run-2", ended=False)])
        self.assertEqual((metrics.runs, metrics.open_runs, metrics.lost_events), (2, 1, 1))
        self.assertIsNone(metrics.decisions[0].tool)  # its tool_call was lost, and it still counts

    def test_nothing_happened(self) -> None:
        self.assertEqual(shield_metrics([]).decisions, ())


if __name__ == "__main__":
    unittest.main()
