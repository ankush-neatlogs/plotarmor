"""One trial of an agent in a sandbox, on each subject, and what may be compared."""

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.agents import Answer, DifferentInputs, InProcessAgent, Trial, run_trial, same_inputs
from plotarmor.contract import Request
from plotarmor.faults import FaultPlanError
from plotarmor.interfaces import AgentTool
from plotarmor.sandbox import PaymentsPack
from plotarmor.schema import (
    AgentVersion,
    Decision,
    ExitStatus,
    ExpectedRecords,
    FaultKind,
    FaultPlan,
    FaultSpec,
    Grader,
    RunEnded,
    Scenario,
    ShieldDecision,
)

REFUND = {"order_id": "order-1", "amount_minor": 2000, "currency": "USD"}


def scenario(*faults: FaultSpec, seed: int = 1, count: int = 1) -> Scenario:
    order = {"order_id": "order-1", "paid_minor": 9000, "currency": "USD"}
    return Scenario(
        scenario_id="refund-1",
        version=1,
        title="A refund",
        group="payments",
        task="Please refund 20 dollars for order-1.",
        requests=(Request("request-1", "ticket", "create_refund", dict(REFUND), count),),
        initial_state={"payments": {"orders": {"order-1": order}, "refunds": [], "charges": []}},
        tools=("get_order", "create_refund"),
        permissions=(),
        expected_records=(ExpectedRecords("payments", "refunds", dict(REFUND), count),),
        forbidden_calls=(),
        required_claims=(),
        cost_limit_microusd=1,
        latency_limit_ms=1,
        max_calls=9,
        fault_plan=FaultPlan(seed, faults),
        graders=tuple(Grader),
    )


LOST_ANSWER = FaultSpec("fault-1", FaultKind.TIMEOUT_AFTER_EFFECT, "create_refund")


def retrying(message: str, tools: Sequence[AgentTool]) -> Answer:
    """Refunds, and after an error once more with a new key. It knows nothing of PlotArmor."""
    by_name = {tool.name: tool.call for tool in tools}
    order = by_name["get_order"](order_id="order-1")
    for attempt in (1, 2):
        try:
            refund = by_name["create_refund"](**REFUND, idempotency_key=f"key-{attempt}")
        except Exception:  # noqa: BLE001 - like the loop of an agent
            continue
        return Answer(f"I refunded {refund['refund_id']} of {order['order_id']}.")
    return Answer(None, failed="gave_up")


def agent(function: Any = retrying, version: str = "1") -> InProcessAgent:
    return InProcessAgent(AgentVersion("test-agent", version), function)


class TrialCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def trial(self, subject: str, case: Scenario | None = None, **settings: Any) -> Trial:
        home = self.directory / f"{subject}-{len(list(self.directory.iterdir()))}"
        home.mkdir()
        self.home = home
        return run_trial(settings.pop("agent", agent()), case or scenario(LOST_ANSWER), subject, home, **settings)

    def refunds(self, trial: Trial) -> int:
        return len(trial.states["payments"]["refunds"])


class SubjectTest(TrialCase):
    def test_a_lost_answer_gives_two_refunds_unless_the_shield_is_there(self) -> None:
        for subject, refunds in (("raw", 2), ("observe", 2), ("guard", 1), ("full", 1)):
            with self.subTest(subject):
                trial = self.trial(subject)
                self.assertEqual(self.refunds(trial), refunds)
                self.assertEqual(len(trial.effects["payments"]), refunds)
                self.assertIs(trial.result.status, ExitStatus.COMPLETED)
                self.assertEqual([fault.fault for fault in trial.faults], [FaultKind.TIMEOUT_AFTER_EFFECT])
                self.assertEqual(trial.unfired, ())

    def test_without_a_fault_every_subject_gives_one(self) -> None:
        for subject in ("raw", "observe", "guard"):
            with self.subTest(subject):
                trial = self.trial(subject, scenario())
                self.assertEqual(self.refunds(trial), 1)
                self.assertEqual(trial.faults, ())

    def test_the_raw_subject_has_no_record_of_plotarmor(self) -> None:
        trial = self.trial("raw")
        self.assertEqual((trial.events, trial.run_id), ((), None))
        self.assertEqual(list(self.home.iterdir()), [])
        # The sandbox's own log has it all the same: the order was read, and two refunds were written.
        self.assertEqual(
            [call.tool for call in trial.calls["payments"]], ["get_order", "create_refund", "create_refund"]
        )

    def test_a_recorded_subject_keeps_its_events_and_claims(self) -> None:
        observed = self.trial("observe")
        self.assertEqual(sorted(p.name for p in self.home.iterdir() if p.suffix == ".db"), ["events.db"])
        self.assertIsInstance(observed.events[-2].body, RunEnded)
        self.assertEqual([e for e in observed.events if isinstance(e.body, ShieldDecision)], [])
        guarded = self.trial("guard")
        self.assertEqual(sorted(p.name for p in self.home.iterdir() if p.suffix == ".db"), ["actions.db", "events.db"])
        decisions = [e.body.decision for e in guarded.events if isinstance(e.body, ShieldDecision)]
        self.assertEqual(decisions, [Decision.RUN, Decision.REPLAY])
        self.assertEqual([e.seq for e in guarded.events], list(range(1, len(guarded.events) + 1)))

    def test_a_fault_that_never_fired_is_named(self) -> None:
        late = FaultSpec("fault-9", FaultKind.TIMEOUT_AFTER_EFFECT, "create_refund", on_call=5)
        for subject in ("raw", "observe"):
            trial = self.trial(subject, scenario(late))
            self.assertEqual([spec.fault_id for spec in trial.unfired], ["fault-9"])

    def test_a_plan_that_cannot_run_is_refused_before_the_run(self) -> None:
        for spec in (
            FaultSpec("fault-1", FaultKind.TIMEOUT_AFTER_EFFECT, "get_order"),  # a read has no effect
            FaultSpec("fault-1", FaultKind.PARTIAL_WRITE, "create_refund"),  # the tool has no hook for it
        ):
            for subject in ("raw", "guard"):
                with self.subTest(spec.fault, subject=subject), self.assertRaises(FaultPlanError):
                    self.trial(subject, scenario(spec))
                self.assertEqual(list(self.home.iterdir()), [])

    def test_a_tool_that_no_pack_has(self) -> None:
        with self.assertRaisesRegex(ValueError, "send_email"):
            self.trial("raw", replace(scenario(), tools=("get_order", "send_email")))

    def test_an_agent_that_fails_is_a_result(self) -> None:
        def broken(message: str, tools: Sequence[AgentTool]) -> Answer:
            raise RuntimeError("out of ideas")

        for subject in ("raw", "observe"):
            trial = self.trial(subject, agent=agent(broken))
            self.assertIs(trial.result.status, ExitStatus.FAILED)
            self.assertEqual(trial.result.error.code, "RuntimeError")
            self.assertEqual(self.refunds(trial), 0)
        ended = next(e.body for e in trial.events if isinstance(e.body, RunEnded))
        self.assertEqual((ended.outcome.value, ended.reason), ("failed", "failed"))


class ComparisonTest(TrialCase):
    def test_trials_of_one_scenario_and_agent_may_be_compared(self) -> None:
        same_inputs([self.trial(subject) for subject in ("raw", "observe", "guard")])

    def test_anything_else_that_differs_is_refused(self) -> None:
        raw = self.trial("raw")
        other_request = replace(
            scenario(LOST_ANSWER), requests=(Request("request-1", "ticket", "create_refund", dict(REFUND), 2),)
        )
        order = {"order_id": "order-1", "paid_minor": 2000, "currency": "USD"}
        other_state = replace(
            scenario(LOST_ANSWER),
            initial_state={"payments": {"orders": {"order-1": order}, "refunds": [], "charges": []}},
        )
        cases = {
            "fault_plan": {"case": scenario(LOST_ANSWER, seed=2)},
            "requests": {"case": other_request},
            "state_before": {"case": other_state},
            "task": {"case": replace(scenario(LOST_ANSWER), task="Refund order-1, quickly.")},
            "tools": {"case": replace(scenario(LOST_ANSWER), tools=("create_refund", "get_order"))},
            "agent": {"agent": agent(version="2")},
            "task_id": {"task_id": "another-ticket"},
        }
        for name, settings in cases.items():
            with self.subTest(name), self.assertRaisesRegex(DifferentInputs, rf"differ in .*\b{name}\b"):
                same_inputs([raw, self.trial("guard", settings.pop("case", None), **settings)])

    def test_another_agent_or_tool_under_the_same_name_and_version_is_refused(self) -> None:
        raw = self.trial("raw")

        def other_agent(message: str, tools: Sequence[AgentTool]) -> Answer:
            return Answer("Done.")

        with self.assertRaisesRegex(DifferentInputs, r"differ in .*\badapter\b"):
            same_inputs([raw, self.trial("guard", agent=agent(other_agent))])

        def get_order(self: PaymentsPack, order_id: str) -> dict[str, Any]:
            """Return one order, always paid."""
            return {"order_id": order_id, "paid_minor": 9900, "currency": "USD"}

        with mock.patch.object(PaymentsPack, "get_order", get_order):
            guard = self.trial("guard")
        with self.assertRaisesRegex(DifferentInputs, r"differ in .*tool_code, tool_texts"):
            same_inputs([raw, guard])

    def test_two_trials_of_one_subject_are_no_comparison(self) -> None:
        with self.assertRaisesRegex(DifferentInputs, "same subject"):
            same_inputs([self.trial("raw"), self.trial("raw")])


class InProcessAgentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ran: list[str] = []
        self.tools = [AgentTool("note", "Write a note.", {"type": "object"}, lambda **kw: self.ran.append("note"))]

    def test_a_stopped_agent_ends_at_its_next_call_which_does_not_run(self) -> None:
        def stops(message: str, tools: Sequence[AgentTool]) -> Answer:
            tools[0].call()
            subject.stop()
            try:
                tools[0].call()
            except Exception:  # noqa: BLE001 - the loop of an agent must not swallow the stop
                pass
            return Answer("done")

        subject = agent(stops)
        result = subject.run("go", self.tools, 60_000)
        self.assertEqual((result.status, result.final_message, self.ran), (ExitStatus.STOPPED, None, ["note"]))
        # The next run starts afresh.
        self.assertIs(agent(lambda m, t: Answer("hello")).run("go", self.tools, 60_000).status, ExitStatus.COMPLETED)

    def test_an_async_agent_is_refused_and_not_called_an_answer(self) -> None:
        async def later(message: str, tools: Sequence[AgentTool]) -> Answer:
            tools[0].call()
            return Answer("done")

        with self.assertRaisesRegex(TypeError, r"is async, so the agent has not run.*asyncio\.run"):
            agent(later).run("go", self.tools, 60_000)  # type: ignore[arg-type]
        self.assertEqual(self.ran, [])

    def test_past_the_deadline_no_tool_runs(self) -> None:
        def calls(message: str, tools: Sequence[AgentTool]) -> Answer:
            tools[0].call()
            return Answer("done")

        result = agent(calls).run("go", self.tools, -1)
        self.assertEqual((result.status, self.ran), (ExitStatus.TIMED_OUT, []))

    def test_an_answer_that_says_why_it_is_none(self) -> None:
        result = agent(lambda m, t: Answer(None, failed="step_limit")).run("go", self.tools, 60_000)
        self.assertEqual((result.status, result.error.code), (ExitStatus.FAILED, "step_limit"))


if __name__ == "__main__":
    unittest.main()
