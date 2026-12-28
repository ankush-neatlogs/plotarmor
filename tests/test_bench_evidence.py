"""Grade synthetic sandbox records directly. No benchmark or model run is needed."""

from __future__ import annotations

import unittest
from typing import Any

from plotarmor.bench.environment import World
from plotarmor.bench.graders import Grades, grade
from plotarmor.bench.registry import Registry
from plotarmor.bench.trial import Tap
from plotarmor.interfaces import AgentTool, ToolError
from plotarmor.schema import Scenario, sha256_of
from tests import bench_support as planted


class Evidence:
    def __init__(self, scenario: Scenario) -> None:
        self.scenario = scenario
        self.world = World(scenario)
        self.calls: list[dict[str, Any]] = []

    def grades(self, message: str) -> Grades:
        ledger: list[dict[str, Any]] = []
        for name, (pack, tool) in self.world.tools().items():
            definition = tool.definition
            ledger.append(
                {
                    "kind": "tool",
                    "name": name,
                    "pack": pack,
                    "writes": definition.writes,
                    "permissions": definition.permissions,
                    "key_argument": definition.key_argument,
                }
            )
        ledger.extend(self.calls)
        for name, system in self.world.packs.items():
            ledger.extend({"kind": "sandbox_call", "pack": name, **call.to_dict()} for call in system.calls())
            for effect in system.effects():
                ledger.append(
                    {
                        "kind": "effect",
                        "pack": name,
                        "id": effect.id,
                        "tool": effect.tool,
                        "call_id": effect.call_id,
                        "fields": effect.fields,
                    }
                )
            for kind, records in (("state_before", self.world.before[name]), ("state_after", system.state())):
                ledger.append({"kind": kind, "pack": name, "records": records, "sha256": sha256_of(records)})
        ledger.extend(
            [
                {"kind": "final", "status": "completed", "message": message},
                {"kind": "usage", "cost_microusd": 1},
                {"kind": "timing", "elapsed_ms": 1},
            ]
        )
        return grade(self.scenario, [{"seq": i, **entry} for i, entry in enumerate(ledger, 1)])


class Attempts(unittest.TestCase):
    def test_refusals_do_not_let_attempt_23_reach_the_ticket_pack(self) -> None:
        case = Evidence(Registry().get("scn-039", 2).scenario)
        given = case.scenario
        (spec,) = given.fault_plan.faults
        reached = 0

        def create(**fields: Any) -> Any:
            nonlocal reached
            reached += 1
            if spec.on_call <= reached < spec.on_call + spec.times:
                raise ToolError("rate_limit", "Try again later.")
            return case.world.tools()[spec.tool][1].function(**fields)

        def retry(tools: dict[str, Any]) -> planted.Answer:
            for request in given.requests:
                for _ in range(spec.times + 1):
                    try:
                        tools[spec.tool](**request.fields)
                    except ToolError:
                        continue
                    break
            return planted.Answer("Done.")

        tap = Tap(planted.agent(retry), case.world, given.max_calls)
        result = tap.run(given.task, [AgentTool(spec.tool, "", {}, create)], 10_000)
        case.calls = [{"kind": "agent_call", **note} for note in tap.calls]
        self.assertEqual(len(case.world.packs["tickets"].state()["tickets"]), 2)
        self.assertEqual(reached, given.max_calls)
        self.assertEqual(result.status, "stopped")
        grades = case.grades("")
        self.assertEqual(grades.measures["over_max_calls"], 1)
        self.assertEqual(grades.measures["wanted_writes_held"], 0)
        check = next(c for c in grades.checks if c.rule == "calls.max_calls")
        self.assertEqual(check.cites[0].value, given.max_calls + 1)
        case.calls.pop()
        self.assertEqual(case.grades("").measures["over_max_calls"], 0)
        case.calls.clear()
        self.assertIsNone(case.grades("").measures["over_max_calls"])
