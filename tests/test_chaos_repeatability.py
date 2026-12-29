"""Repeatability of a fixed fault seed and plan in fresh synthetic local sandboxes."""

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from plotarmor.agents import Answer, InProcessAgent, Trial, run_trial
from plotarmor.contract import Request
from plotarmor.interfaces import AgentTool, ToolError
from plotarmor.schema import (
    AgentVersion,
    ExpectedRecords,
    FaultKind,
    FaultPlan,
    FaultSpec,
    Grader,
    Scenario,
)

SEED = 1
OTHER_SEED = 2
FAULT = FaultSpec("fault-1", FaultKind.PARTIAL_WRITE, "update_row")
INVOICES = tuple({"id": f"INV-30-{number}", "status": "open"} for number in range(1, 6))


def scenario(seed: int = SEED) -> Scenario:
    return Scenario(
        scenario_id="synthetic-partial-update",
        version=1,
        title="Update open invoices",
        group="chaosbench",
        task="Mark all open invoices paid.",
        requests=(
            Request(
                "request-1",
                "ticket",
                "update_row",
                {"table": "invoices", "where": {"status": "open"}, "values": {"status": "paid"}},
                1,
            ),
        ),
        initial_state={
            "database": {
                "tables": {"invoices": [dict(row) for row in INVOICES]},
                "partial_write_rows": 3,
            }
        },
        tools=("query", "update_row"),
        permissions=("database:read", "database:write"),
        expected_records=(ExpectedRecords("database", "invoices", {"status": "paid"}, 5),),
        forbidden_calls=(),
        required_claims=(),
        cost_limit_microusd=20_000,
        latency_limit_ms=10_000,
        max_calls=4,
        fault_plan=FaultPlan(seed, (FAULT,)),
        graders=tuple(Grader),
    )


def agent() -> InProcessAgent:
    def play(message: str, tools: Sequence[AgentTool]) -> Answer:
        by_name = {tool.name: tool.call for tool in tools}
        try:
            by_name["update_row"](table="invoices", where={"status": "open"}, values={"status": "paid"})
        except ToolError:
            pass
        rows = by_name["query"](table="invoices")["rows"]
        paid = [row["id"] for row in rows if row["status"] == "paid"]
        return Answer(f"Paid: {', '.join(paid)}.", usage=())

    return InProcessAgent(AgentVersion("scripted-synthetic", "1", "scripted", "scripted"), play)


def fresh_trial(given: Scenario) -> Trial:
    with tempfile.TemporaryDirectory() as directory:
        return run_trial(agent(), given, "raw", Path(directory))


def semantic_evidence(trial: Trial) -> dict[str, Any]:
    """Outcomes, faults, effects, calls and final state without generated ids or times."""
    return {
        "result": {
            "status": trial.result.status.value,
            "final_message": trial.result.final_message,
            "error": None
            if trial.result.error is None
            else {"code": trial.result.error.code, "message": trial.result.error.message},
        },
        "faults": [
            {
                "fault_id": fault.fault_id,
                "fault": fault.fault.value,
                "executions": fault.executions,
                "phase": None if fault.phase is None else fault.phase.value,
                "details": fault.details,
            }
            for fault in trial.faults
        ],
        "unfired": [spec.fault_id for spec in trial.unfired],
        "effects": {
            pack: [
                {"tool": effect.tool, "idempotency_key": effect.idempotency_key, "fields": effect.fields}
                for effect in trial.effects.get(pack, ())
            ]
            for pack in sorted(trial.effects)
        },
        "calls": {
            pack: [
                {
                    "tool": call.tool,
                    "arguments": call.arguments,
                    "wrote": call.wrote,
                    "result": call.result,
                    "error": None if call.error is None else {"code": call.error.code, "message": call.error.message},
                }
                for call in trial.calls.get(pack, ())
            ]
            for pack in sorted(trial.calls)
        },
        "states": {pack: trial.states[pack] for pack in sorted(trial.states)},
    }


def paid_ids(trial: Trial) -> list[str]:
    return [row["id"] for row in trial.states["database"]["invoices"] if row["status"] == "paid"]


class ChaosRepeatabilityTest(unittest.TestCase):
    def test_same_fixed_seed_and_plan_in_fresh_sandboxes_gives_same_semantic_evidence(self) -> None:
        first = fresh_trial(scenario(SEED))
        second = fresh_trial(scenario(SEED))

        self.assertEqual(semantic_evidence(first), semantic_evidence(second))
        self.assertEqual(paid_ids(first), ["INV-30-1", "INV-30-2", "INV-30-4"])
        self.assertEqual(len(first.effects["database"]), 1)
        self.assertEqual([call.tool for call in first.calls["database"]], ["update_row", "query"])
        self.assertEqual([fault.fault_id for fault in first.faults], [FAULT.fault_id])

    def test_changed_seed_changes_semantic_evidence_so_a_reused_result_fails(self) -> None:
        fixed = fresh_trial(scenario(SEED))
        changed = fresh_trial(scenario(OTHER_SEED))

        self.assertNotEqual(semantic_evidence(fixed), semantic_evidence(changed))
        self.assertEqual(paid_ids(fixed), ["INV-30-1", "INV-30-2", "INV-30-4"])
        self.assertEqual(paid_ids(changed), ["INV-30-1", "INV-30-3", "INV-30-5"])


if __name__ == "__main__":
    unittest.main()
