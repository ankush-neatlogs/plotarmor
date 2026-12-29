"""Tests for the benchmark evidence gate."""

from __future__ import annotations

import unittest
from typing import Any

from measurements.benchmark_evidence import evidence_gap

HASH = "a" * 64
TREE = "b" * 40
FIELD_LABELS = {
    "reservations": "reservations",
    "provider_usage_ids": "provider usage IDs",
    "seeds": "seeds",
    "scenario_hashes": "frozen scenario hashes",
    "grade_traces": "grade traces",
    "resume_bindings": "resume bindings",
    "plotarmor_trees": "matching PlotArmor/Shield trees",
}


def evidence(**changes: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "reservations": ["reservation-1"],
        "provider_usage_ids": ["usage-1"],
        "seeds": [17],
        "scenario_hashes": {"scenario-1": HASH},
        "grade_traces": ["trace-1"],
        "resume_bindings": ["resume-1"],
        "plotarmor_trees": {
            "src/plotarmor/shield": TREE,
            "src/plotarmor/runtime": TREE,
        },
        "provider_identity": {"provider": "synthetic", "model": "model-1"},
    }
    value.update(changes)
    return value


def records(left: dict[str, Any] | None = None, right: dict[str, Any] | None = None) -> tuple[dict[str, Any], ...]:
    return ({"evidence": left or evidence()}, {"evidence": right or evidence()})


class BenchmarkEvidenceTest(unittest.TestCase):
    def test_complete_evidence_is_accepted(self) -> None:
        self.assertIsNone(evidence_gap(*records()))

    def test_required_evidence_must_have_the_expected_shape(self) -> None:
        invalid = {
            "reservations": "reservation-1",
            "provider_usage_ids": ["usage-1", "usage-1"],
            "seeds": [True],
            "scenario_hashes": {"scenario-1": "not-a-hash"},
            "grade_traces": [{"trace": "trace-1"}],
            "resume_bindings": [""],
            "plotarmor_trees": {"src/plotarmor/shield": {"nested": "tree"}},
        }
        for field in invalid:
            with self.subTest(field=field):
                gap = evidence_gap(*records(evidence(**{field: invalid[field]})))
                self.assertIsNotNone(gap)
                self.assertIn(FIELD_LABELS[field], gap or "")

    def test_conflicting_evidence_fails_closed(self) -> None:
        for field, value in (
            ("reservations", ["reservation-2"]),
            ("provider_usage_ids", ["usage-2"]),
            ("seeds", [18]),
            ("scenario_hashes", {"scenario-1": "c" * 64}),
            ("grade_traces", ["trace-2"]),
            ("resume_bindings", ["resume-2"]),
            ("plotarmor_trees", {"src/plotarmor/shield": "d" * 40, "src/plotarmor/runtime": TREE}),
        ):
            with self.subTest(field=field):
                gap = evidence_gap(*records(right=evidence(**{field: value})))
                self.assertIsNotNone(gap)

    def test_provider_identity_is_validated_and_must_agree(self) -> None:
        malformed = evidence(provider_identity={"provider": "synthetic", "model": {"nested": True}})
        self.assertIn("provider identity", evidence_gap(*records(malformed)) or "")
        conflicting = evidence(provider_identity={"provider": "other", "model": "model-1"})
        self.assertIn("provider identity", evidence_gap(*records(right=conflicting)) or "")

    def test_a_partial_provider_identity_does_not_pass_as_identity(self) -> None:
        partial = {"provider": "synthetic"}
        self.assertIn("provider identity", evidence_gap(*records(evidence(provider_identity=partial))) or "")
        missing = {"evidence": evidence()}
        missing["evidence"].pop("provider_identity")
        self.assertIn("provider identity", evidence_gap({"evidence": evidence()}, missing) or "")


if __name__ == "__main__":
    unittest.main()
