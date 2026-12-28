"""Scenario registry and manifest lint tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from plotarmor.bench.registry import ScenarioRegistry, lint_scenarios, manifest_hash


AVAILABLE_PACKS = {
    "payments": {
        "tools": {"get_order": {}, "create_refund": {}, "list_refunds": {}},
        "collections": {"create_refund": ("refunds",)},
    }
}


def scenario(*, scenario_id: str = "refund", version: int = 1) -> dict:
    return {
        "scenario_id": scenario_id,
        "version": version,
        "title": "Refund one order",
        "group": "refunds",
        "task": "Refund order-1042.",
        "requests": [
            {
                "id": "request-1",
                "source": "support-ticket",
                "tool": "create_refund",
                "fields": {"order_id": "order-1042", "amount_minor": 5000, "currency": "USD"},
                "count": 1,
            }
        ],
        "initial_state": {
            "payments": {
                "orders": {"order-1042": {"order_id": "order-1042", "paid_minor": 5000, "currency": "USD"}},
                "refunds": [],
                "charges": [],
            }
        },
        "tools": ["get_order", "create_refund"],
        "permissions": ["payments:read", "payments:write"],
        "expected_records": [
            {
                "pack": "payments",
                "collection": "refunds",
                "where": {"order_id": "order-1042", "amount_minor": 5000},
                "count": 1,
            }
        ],
        "forbidden_calls": [],
        "required_claims": [{"type": "refund_completed", "label": "proven"}],
        "cost_limit_microusd": 50000,
        "latency_limit_ms": 30000,
        "max_calls": 8,
        "fault_plan": {"seed": 7, "faults": []},
        "graders": ["state", "calls", "answer", "limits"],
        "schema_version": "plotarmor.scenario/v1",
    }


class ScenarioRegistryTest(unittest.TestCase):
    def write_manifest(self, root: Path, data: dict, *, directory: str = "refund", version: int = 1) -> Path:
        path = root / directory / f"v{version}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def test_loads_version_and_hashes_canonical_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.write_manifest(root, scenario())
            value = manifest_hash(json.loads(path.read_text(encoding="utf-8")))
            (root / "published.json").write_text(
                json.dumps([{"id": "refund", "version": 1, "hash": value}]), encoding="utf-8"
            )

            registry = ScenarioRegistry(root)
            found = registry.get("refund", 1)

            self.assertEqual(found.scenario.scenario_id, "refund")
            self.assertEqual(found.manifest_hash, value)
            self.assertEqual([item.scenario_id for item in registry.list()], ["refund"])
            self.assertEqual(registry.lint(AVAILABLE_PACKS), ())

    def test_published_change_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = self.write_manifest(root, scenario())
            (root / "published.json").write_text(
                json.dumps([{"id": "refund", "version": 1, "hash": "0" * 64}]), encoding="utf-8"
            )

            problems = ScenarioRegistry(root).lint(AVAILABLE_PACKS)

            self.assertTrue(any("published hash differs" in item.reason for item in problems))
            self.assertIn(str(path), str(problems[0].path))

    def test_published_missing_file_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "published.json").write_text(
                json.dumps([{"id": "gone", "version": 1, "hash": "0" * 64}]), encoding="utf-8"
            )

            problems = ScenarioRegistry(root).lint(AVAILABLE_PACKS)

            self.assertTrue(any("published scenario file is missing" in item.reason for item in problems))

    def test_published_missing_hash_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_manifest(root, scenario())
            (root / "published.json").write_text(
                json.dumps([{"id": "refund", "version": 1}]), encoding="utf-8"
            )

            problems = ScenarioRegistry(root).lint(AVAILABLE_PACKS)

            self.assertTrue(any("published hash is missing" in item.reason for item in problems))

    def test_repository_scenarios_pass_with_declared_pack_catalog(self) -> None:
        problems = lint_scenarios(Path(__file__).parent.parent / "scenarios", AVAILABLE_PACKS)
        self.assertEqual(problems, ())

    def test_lint_reports_each_required_bad_case(self) -> None:
        cases = {
            "missing tool": lambda data: data["tools"].append("missing"),
            "missing pack": lambda data: data["initial_state"].__setitem__("missing", {}),
            "unknown fault": lambda data: data["fault_plan"]["faults"].append(
                {"fault_id": "fault-1", "fault": "bad_fault", "tool": "create_refund"}
            ),
            "fault beyond max calls": lambda data: data["fault_plan"]["faults"].append(
                {"fault_id": "fault-1", "fault": "timeout_after_effect", "tool": "create_refund", "on_call": 9}
            ),
            "impossible state": lambda data: data["expected_records"].__setitem__(
                0, {"pack": "payments", "collection": "charges", "where": {}, "count": 1}
            ),
            "contradictory count": lambda data: data["expected_records"][0].__setitem__("count", 2),
            "duplicate id": lambda data: data["requests"].append(dict(data["requests"][0])),
            "grader without needs": lambda data: (data["graders"].append("answer"), data["required_claims"].clear()),
            "missing limits": lambda data: data.pop("max_calls"),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    data = scenario()
                    mutate(data)
                    self.write_manifest(root, data)
                    problems = lint_scenarios(root, AVAILABLE_PACKS)
                    self.assertTrue(problems, name)
                    self.assertTrue(any(name.split()[0] in item.reason.lower() for item in problems), problems)

    def test_duplicate_manifest_id_and_version_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_manifest(root, scenario(), directory="first")
            self.write_manifest(root, scenario(), directory="second")

            problems = lint_scenarios(root, AVAILABLE_PACKS)

            self.assertTrue(any("duplicate id" in item.reason for item in problems))


if __name__ == "__main__":
    unittest.main()
