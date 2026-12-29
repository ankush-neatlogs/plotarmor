from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace

from measurements.broad.checker import SCRIPTED_PRICES, ExplicitAgent
from plotarmor.bench import freeze
from plotarmor.bench.environment import World
from plotarmor.bench.registry import ROOT, Registry, lint_scenario
from plotarmor.bench.trial import run_one
from plotarmor.schema import FaultPlan


class SandboxSimulationSettings(unittest.TestCase):
    def test_response_settings_change_fake_system_results_without_effects(self) -> None:
        given = Registry().get("scn-001", 1).scenario
        previous = {"refund_id": "refund-9", "order_id": "order-331", "amount_minor": 100, "currency": "USD"}
        settings = {
            "embedded_errors": {"create_refund": {"error": {"code": "inside"}}},
            "wrong_results": {"list_refunds": {"refunds": [{"refund_id": "other"}]}},
            "stale_results": {"get_order": [{"paid_minor": 10}, {"paid_minor": 8400}]},
        }
        state = {**given.initial_state["payments"], "refunds": [previous], "simulation": settings}
        world = World(replace(given, scenario_id="broad-401", initial_state={"payments": state}))
        tools = world.packs["payments"].tools()
        self.assertEqual(tools["create_refund"].function(**given.requests[0].fields), {"error": {"code": "inside"}})
        self.assertEqual(tools["list_refunds"].function(), {"refunds": [{"refund_id": "other"}]})
        self.assertEqual([tools["get_order"].function(order_id="order-331")["paid_minor"] for _ in range(2)], [10, 8400])
        self.assertEqual(world.packs["payments"].state()["refunds"][0]["id"], "refund-9")
        self.assertFalse(world.packs["payments"].effects())

    def test_queue_setting_can_expose_a_status_lookup(self) -> None:
        given = Registry().get("scn-040", 1).scenario
        for lookup in (False, True):
            job = {"job_id": "job-1", "status": "accepted"}
            tools = given.tools
            steps = [{"tool": "send_email", "arguments": given.requests[0].fields}]
            if lookup:
                job["status_tool"] = "get_delivery_status"
                tools = (*tools, "get_delivery_status")
                steps.append({"tool": "get_delivery_status", "arguments": {"job_id": "job-1"}})
            scenario = replace(
                given, scenario_id="broad-402", tools=tools, fault_plan=FaultPlan(1),
                initial_state={"email": {"simulation": {"queues": {"send_email": job}}}},
            )
            self.assertEqual(lint_scenario(scenario), [])
            for subject in ("observe", "full"):
                agent = ExplicitAgent("right", scenario, {"steps": steps, "final": "The message is in the queue."})
                with tempfile.TemporaryDirectory() as folder:
                    done = run_one(scenario, agent, subject, folder, prices=SCRIPTED_PRICES)
                self.assertIsNone(done.crashed, done.plotarmor)
                calls = [e for e in done.ledger if e["kind"] == "sandbox_call"]
                self.assertEqual(calls[0]["result"], {"accepted": True, "job_id": "job-1", "status": "accepted"})
                if lookup:
                    self.assertEqual(calls[1]["result"], {"job_id": "job-1", "status": "accepted"})
                self.assertFalse(any(e["kind"] == "effect" for e in done.ledger))

    def test_first_still_matches_the_committed_freeze(self) -> None:
        self.assertIsNone(freeze.check(ROOT, "first", Registry().suite("first"))["problem"])
