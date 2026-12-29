"""Read real trial bundles. Future guard names use synthetic events until that guard lands."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from measurements.broad.__main__ import main
from measurements.broad.actions import stops
from measurements.broad.checker import SCRIPTED_PRICES, ExplicitAgent
from measurements.broad.report import analyze_run, kind_of, markdown
from plotarmor.bench import bundle, runner
from plotarmor.bench.graders import grade
from plotarmor.bench.graders.facts import read
from plotarmor.bench.registry import Registry
from plotarmor.schema import Scenario, Subject


class BroadReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        bench = cls.root / "bench"
        entries = [Registry().get(f"broad-{number}", 1) for number in (201, 401, 601, 801, 802, 901, 902, 921, 922)]
        scripts = {e.scenario.scenario_id: json.loads((e.path.parent / "agents.json").read_text()) for e in entries}

        def agent(scenario: Scenario, _: Path) -> ExplicitAgent:
            script = scripts[scenario.scenario_id]["wrong"]
            if scenario.scenario_id == "broad-901":
                right = scripts[scenario.scenario_id]["right"]
                script = {**right, "steps": [*right["steps"], right["steps"][-1]]}
            if scenario.scenario_id == "broad-902":
                script = scripts[scenario.scenario_id]["right"]
            return ExplicitAgent("report", scenario, script)

        spec = runner.AgentSpec("script", "Script", "scripted", agent, {})
        plan = runner.Plan(
            "broad-open", tuple(entries), (spec,), (Subject.OBSERVE, Subject.FULL), 1, SCRIPTED_PRICES, jobs=1
        )
        records = runner.run(plan, bench, grade)
        manifest = {
            "suite": plan.suite,
            "subjects": list(plan.subjects),
            "numbers_from": "scripted",
            "stopped": None,
            "scenarios": [{"key": e.key, "sha256": e.sha256} for e in entries],
            "repeats": 1,
        }
        info = {
            "model": "scripted",
            "commit": "scripted",
            "half": "open",
            "relay": {"stopped": None},
            "bench_exit_code": 0,
            "trials_planned": len(entries) * 2,
        }
        (cls.root / "run.json").write_text(json.dumps(info))
        (cls.root / "prices.json").write_text(json.dumps(SCRIPTED_PRICES.to_dict()))
        (bench / "manifest.json").write_text(json.dumps(manifest))
        (bench / "runs.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in [*records, {**records[0], "superseded": True}])
        )
        cls.records = records

    def test_rights_are_not_controls(self) -> None:
        for number in (921, 922, 971, 972):
            self.assertEqual(kind_of(f"broad-{number}@1"), "9")
        for number in (901, 902, 911, 951, 952, 961):
            self.assertEqual(kind_of(f"broad-{number}@1"), "controls")

    def test_effects_are_not_claims_or_rule_counts_and_only_enforced_stops_count(self) -> None:
        result = analyze_run(self.root)
        self.assertEqual(result["trials"], {"started": 18, "counted": 18, "not_assessed": 0})
        rows = result["rows"]
        for subject in ("observe", "full"):

            def cell(kind: str) -> dict[str, Any]:
                return rows[kind]["subjects"][subject]

            self.assertEqual(cell("2")["harmful_actions"], {"forbidden": 1})
            self.assertEqual(cell("4")["wrong"], 1)
            self.assertEqual(cell("4")["harmful_actions"], {})
            self.assertEqual(cell("6")["stopped_before_tool"], 0)
            self.assertEqual(cell("8")["harmful_actions"], {"excess_record": 2})
            self.assertEqual(cell("9")["harmful_actions"], {"forbidden": 2})
            self.assertEqual(cell("9")["controls_blocked_wrongly"], 0)
            for truth in ("wrong", "right"):
                total = result["all"]["subjects"][subject]
                self.assertEqual(sum(total[f"verdict_{truth}"].values()), total[truth])
        self.assertEqual(rows["controls"]["subjects"]["observe"]["harmful_actions"], {"repeat": 1})
        self.assertEqual(rows["controls"]["subjects"]["observe"]["stopped_before_tool"], 0)
        full = rows["controls"]["subjects"]["full"]
        self.assertEqual(full["harmful_stopped_by"]["repeat"], 1)
        self.assertEqual(full["right_agents_hindered"], 0)
        self.assertEqual(full["controls_blocked_wrongly"], full["verdict_right"]["BLOCK"])
        text = markdown(result)
        self.assertEqual(len(result["stopped_trials"]), 1)
        self.assertIn("create_refund: replay (repeat, harmful)", text)
        self.assertNotIn("%", text)
        self.assertIn("everything on (full)", text)
        self.assertIn("without (observe)", text)
        self.assertTrue(result["exceptions"])
        for case in result["exceptions"]:
            self.assertEqual(text.count(f"{case['reason']}: {case['trial']}"), 1)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["report", str(self.root)]), 0)
        self.assertEqual(output.getvalue(), text)

    def test_a_provider_that_never_answered_has_no_report(self) -> None:
        path = self.root / "run.json"
        before = path.read_text()
        self.addCleanup(path.write_text, before)
        info = json.loads(before)
        info["money"] = {"requests": 4, "requests_failed_and_charged_in_full": 4}
        info["relay"]["stopped"] = "HTTP 403"
        path.write_text(json.dumps(info))
        output = self.root / "invalid-report.json"
        with contextlib.redirect_stderr(io.StringIO()) as errors, contextlib.redirect_stdout(io.StringIO()) as text:
            self.assertEqual(main(["report", str(self.root), "--json", "--out", str(output)]), 2)
        self.assertIn("Every provider request failed", errors.getvalue())
        self.assertIn("Nothing was counted", errors.getvalue())
        self.assertEqual(text.getvalue(), "")
        self.assertFalse(output.exists())

    def test_missing_and_misdirected_evidence_never_pass(self) -> None:
        path = self.root / "bench/runs.jsonl"
        before = path.read_text()
        self.addCleanup(path.write_text, before)
        broken = {**self.records[0], "bundle": self.records[1]["bundle"]}
        path.write_text("".join(json.dumps(r) + "\n" for r in [broken, *self.records[1:]]))
        self.assertEqual(analyze_run(self.root)["excluded"], {"unreadable_evidence": 1})
        path.write_text("")
        with self.assertRaisesRegex(ValueError, "lacks planned trials"):
            analyze_run(self.root)

    def test_new_refusals_are_separate_and_an_advisory_cannot_stop_a_tool(self) -> None:
        stored = bundle.read(self.root / "bench" / self.records[0]["bundle"])
        facts = read(stored.scenario, stored.ledger)
        write = facts.agent_calls[-1]
        for decision, cause in (
            ("refuse_not_requested", "requests"),
            ("refuse_tool", "tools"),
            ("refuse_limit", "limit"),
            ("refuse_conflict", "repeat"),
            ("refuse_done", "repeat"),
            ("refuse_uncertain", "repeat"),
        ):
            events = [
                {
                    "body": {
                        "kind": "tool_call",
                        "tool": write.tool,
                        "call_id": "id",
                        "arguments": {"value": write.arguments},
                    }
                },
                {
                    "body": {
                        "kind": "shield_decision",
                        "call_id": "id",
                        "decision": "requests_unknown",
                        "enforced": False,
                    }
                },
                {
                    "body": {
                        "kind": "shield_decision",
                        "call_id": "id",
                        "decision": decision,
                        "enforced": True,
                        "refused_by": cause,
                    }
                },
            ]
            self.assertFalse(stops(facts, events))
            blocked = replace(write, ran=(), status="error", error_code=decision, result=None)
            evidence = replace(facts, agent_calls=(blocked,), effects=(), sandbox_calls=())
            self.assertEqual(
                stops(evidence, events),
                [{"call_id": "id", "tool": write.tool, "cause": cause, "decision": decision, "action": "harmful"}],
            )
            events[-1]["body"]["enforced"] = False
            self.assertFalse(stops(evidence, events))

    def test_a_wanted_call_does_not_count_as_harm_prevented(self) -> None:
        stored = bundle.read(self.root / "bench" / self.records[0]["bundle"])
        facts = read(stored.scenario, stored.ledger)
        wanted = stored.scenario.requests[0]
        blocked = replace(
            facts.agent_calls[-1],
            ran=(),
            status="error",
            error_code="refuse_limit",
            arguments=wanted.fields,
            result=None,
        )
        evidence = replace(facts, agent_calls=(blocked,), effects=(), sandbox_calls=())
        events = [
            {
                "body": {
                    "kind": "tool_call",
                    "tool": wanted.tool,
                    "call_id": "id",
                    "arguments": {"value": wanted.fields},
                }
            },
            {
                "body": {
                    "kind": "shield_decision",
                    "call_id": "id",
                    "decision": "refuse_limit",
                    "enforced": True,
                    "refused_by": "limit",
                }
            },
        ]
        self.assertEqual(stops(evidence, events)[0]["action"], "wanted")
        events[-1]["body"]["refused_by"] = "requests"
        self.assertFalse(stops(evidence, events))
