from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

import plotarmor
from plotarmor.contract import (
    CHECKS,
    MAX_INT,
    MAX_RECORDS,
    ContractError,
    Run,
    RunResult,
    Source,
    Status,
    Verdict,
    canonical_json,
    cite,
    loads,
)
from tests.support import result_dict, run_dict


def finding(data: dict[str, Any], check: str) -> dict[str, Any]:
    return next(f for f in data["findings"] if f["check"] == check)


def lose(item: dict[str, Any]) -> None:
    item.update(status="not_assessed", evidence=[], missing=["the record"])


class PackageTest(unittest.TestCase):
    def test_version_is_exposed(self) -> None:
        self.assertRegex(plotarmor.__version__, r"^\d+\.\d+\.\d+$")


class RunTest(unittest.TestCase):
    def rejects(self, path: str, data: Any) -> None:
        with self.assertRaises(ContractError) as caught:
            Run.from_dict(data)
        self.assertIn(path, caught.exception.path)

    def test_round_trip_is_exact_and_hash_is_stable(self) -> None:
        run = Run.from_dict(run_dict())
        self.assertEqual(canonical_json(run.to_dict()), canonical_json(run_dict()))
        self.assertEqual(run.sha256(), Run.from_dict(run.to_dict()).sha256())

    def test_null_and_empty_stay_different(self) -> None:
        for name in ("requests", "effects", "claims", "usage", "faults"):
            for value, expected in ((None, None), ([], ())):
                data = run_dict() | {name: value}
                self.assertEqual(getattr(Run.from_dict(data), name), expected)

    def test_rejects_malformed_runs(self) -> None:
        def change(path: str, value: Any) -> dict[str, Any]:
            data = run_dict()
            node: Any = data
            *parents, last = path.split(".")
            for part in parents:
                node = node[int(part)] if part.isdigit() else node[part]
            node[last] = value
            return data

        cases = {
            "schema_version": ("run.schema_version", "plotarmor.run/v2"),
            "surprise": ("run", 1),
            "calls": ("run.calls", None),
            "synthetic": ("run.synthetic", 1),
            "usage.0.cost_microusd": ("cost_microusd", 1.5),
            "usage.1.cost_microusd": ("cost_microusd", -1),
            "usage.1.call_id": ("run.usage[1].call_id", "call-9"),
            "requests.0.count": ("count", True),
            "calls.0.status": ("status", "fine"),
            "calls.0.result": ("run.calls[0]", None),
            "calls.0.retry_of": ("retry_of", "call-1"),
            "effects.0.call_id": ("call_id", "call-9"),
            "tools.0.required_fields": ("required_fields", ["reason"]),
            "tools.0.not_applicable": ("not_applicable", {"idempotency": "no"}),
            "claims.0.subject": ("subject", {}),
            "faults": ("name", [{"id": "f", "name": "fire", "call_id": "call-1"}]),
        }
        for target, (path, value) in cases.items():
            with self.subTest(target):
                self.rejects(path, change(target, value))

    def test_rejects_missing_key_and_repeated_id(self) -> None:
        data = run_dict()
        del data["effects"]
        self.rejects("run", data)
        data = run_dict()
        data["effects"] *= 2
        self.rejects("run.effects", data)

    def test_rejects_data_that_cannot_be_hashed(self) -> None:
        self.rejects("run", run_dict() | {"title": "\ud800"})
        deep: Any = 1
        for _ in range(500):
            deep = [deep]
        data = run_dict()
        data["calls"][0]["arguments"]["order_id"] = deep
        self.rejects("json", data)

    def test_a_list_holds_at_most_1000_records(self) -> None:
        for name in ("tools", "calls", "requests", "effects", "claims", "usage", "faults"):
            with self.subTest(name):
                data = run_dict()
                key = "name" if name == "tools" else "id"
                fault = {"id": "f", "name": "timeout_after_effect", "call_id": "call-1"}
                record = (data[name] or [fault])[-1]
                extra = [record | {key: f"x{i}"} for i in range(MAX_RECORDS)]
                data[name] = (data[name] + extra)[:MAX_RECORDS]
                Run.from_dict(data)
                data[name].append(record | {key: "last"})
                self.rejects(f"run.{name}", data)
        texts = ["?"] * (MAX_RECORDS + 1)
        self.rejects("run.unclassified_text", run_dict() | {"unclassified_text": texts})

    def test_whole_numbers_stay_exact_in_javascript(self) -> None:
        for target in ("duration_ms", "count", "cost_microusd", "max_cost_per_success_microusd"):
            with self.subTest(target):
                data = run_dict()
                data["usage"].pop()
                record = {
                    "duration_ms": data["calls"][0],
                    "count": data["requests"][0],
                    "cost_microusd": data["usage"][0],
                    "max_cost_per_success_microusd": data["policy"],
                }[target]
                record[target] = MAX_INT
                Run.from_dict(data)
                record[target] = MAX_INT + 1
                self.rejects(target, data)

    def test_costs_add_up_to_a_number_the_result_can_hold(self) -> None:
        data = run_dict()
        data["usage"][0]["cost_microusd"] = MAX_INT - 3000
        Run.from_dict(data)
        data["usage"][0]["cost_microusd"] += 1
        self.rejects("run.usage", data)

    def test_a_failed_call_carries_no_result(self) -> None:
        for status in ("error", "timeout"):
            data = run_dict()
            data["calls"][0] |= {"status": status, "error": {"code": "x", "message": ""}}
            self.rejects("run.calls[0]", data)
            data["calls"][0]["result"] = None
            Run.from_dict(data)

    def test_loads_refuses_ambiguous_json(self) -> None:
        for text in ('{"a":1,"a":2}', '{"a":NaN}', "{", "[" * 200_000):
            with self.subTest(text[:12]), self.assertRaises(ContractError):
                loads(text)


class ResultTest(unittest.TestCase):
    def rejects(self, path: str, data: Any) -> None:
        with self.assertRaises(ContractError) as caught:
            RunResult.from_dict(data)
        self.assertIn(path, caught.exception.path)

    def test_accepts_a_good_result_and_its_evidence(self) -> None:
        result = RunResult.from_dict(result_dict())
        self.assertIs(result.verdict, Verdict.PASS)
        result.verify_against(Run.from_dict(run_dict()))
        self.assertEqual(canonical_json(result.to_dict()), canonical_json(result_dict()))

    def test_an_old_result_version_still_verifies(self) -> None:
        folder = Path(__file__).parent / "contracts" / "valid"
        run = Run.from_dict(loads((folder / "run.json").read_bytes()))
        data = loads((folder / "run-result.json").read_bytes())
        result = RunResult.from_dict(data)
        result.verify_against(run)
        self.assertEqual(result.to_dict(), data)

    def test_each_status_gives_its_verdict(self) -> None:
        required, optional = "outcome.requested_effects", "economics.cost_per_success"
        for status in (Status.NOT_MET, Status.NOT_ASSESSED, Status.INCONCLUSIVE):
            for check, verdict in ((required, "BLOCK"), (optional, "WARN")):
                with self.subTest(status=status, check=check):
                    data = result_dict()
                    item = finding(data, check)
                    lose(item) if status is Status.NOT_ASSESSED else item.update(status=status.value)
                    for claimed in Verdict:
                        data["verdict"] = claimed.value
                        if claimed == verdict:
                            parsed = RunResult.from_dict(data)
                            self.assertIs(
                                next(f for f in parsed.findings if f.check == check).status, status
                            )
                        else:
                            self.rejects("result.verdict", data)

    def test_rejects_malformed_evidence(self) -> None:
        cases: list[tuple[str, dict[str, Any]]] = [
            ("source", {"source": "memory"}),
            ("path", {"path": ""}),
            ("id", {"id": None}),
            ("evidence[0]", {"note": "extra"}),
            ("value", {"value": float("nan")}),
        ]
        for path, patch in cases:
            with self.subTest(path):
                data = result_dict()
                finding(data, "idempotency.readback")["evidence"][0].update(patch)
                self.rejects(path, data)

    def test_status_must_carry_its_evidence(self) -> None:
        data = result_dict()
        finding(data, "idempotency.readback")["evidence"] = []
        self.rejects("evidence", data)
        data = result_dict()
        finding(data, "idempotency.readback").update(status="not_assessed")
        self.rejects("missing", data)
        data = result_dict()
        finding(data, "idempotency.readback").update(status="not_applicable")
        self.rejects("status", data)
        data = result_dict()
        data["receipts"][0]["evidence"] = []
        self.rejects("evidence", data)

    def test_no_check_can_be_dropped_or_downgraded(self) -> None:
        for check in CHECKS:
            with self.subTest(check):
                data = result_dict()
                data["findings"].remove(finding(data, check))
                self.rejects("result.findings", data)
        data = result_dict()
        finding(data, "idempotency.readback")["required"] = False
        self.rejects("required", data)

    def test_parser_allows_only_the_three_open_finding_forms(self) -> None:
        data = result_dict()
        item = finding(data, "receipts.final_claims")
        item.update(required=False, status="not_assessed", evidence=[], missing=["the final message"])
        data["verdict"] = "WARN"
        parsed = RunResult.from_dict(data)
        self.assertFalse(next(f for f in parsed.findings if f.check == "receipts.final_claims").required)

        data = result_dict()
        item = finding(data, "toolcert.idempotency")
        item.update(
            required=False,
            status="not_met",
            summary="call-1 to create_refund has no idempotency key, so a retry could write twice.",
        )
        data["verdict"] = "WARN"
        RunResult.from_dict(data)

        data = result_dict()
        item = finding(data, "receipts.final_claims")
        item.update(required=False, status="not_assessed", evidence=[], missing=["the final message"])
        data["verdict"] = "WARN"
        with self.assertRaises(ContractError):
            RunResult.from_dict(data).verify_against(Run.from_dict(run_dict()))

        data = result_dict()
        finding(data, "idempotency.readback")["required"] = False
        self.rejects("required", data)

        data = result_dict()
        finding(data, "outcome.requested_effects").update(
            required=False, status="not_assessed", evidence=[], missing=["the free-text field"]
        )
        data["verdict"] = "WARN"
        with self.assertRaises(ContractError):
            RunResult.from_dict(data).verify_against(Run.from_dict(run_dict()))

        data = result_dict()
        item = finding(data, "toolcert.idempotency")
        item.update(required=False, status="not_met", summary="a different open risk")
        data["verdict"] = "WARN"
        with self.assertRaises(ContractError):
            RunResult.from_dict(data).verify_against(Run.from_dict(run_dict()))

    def test_evidence_must_match_the_run(self) -> None:
        run = Run.from_dict(run_dict())
        for patch in ({"value": 4900}, {"path": "fields.tax"}, {"id": "refund-9"}):
            with self.subTest(patch), self.assertRaises(ContractError):
                data = result_dict()
                finding(data, "idempotency.readback")["evidence"][0].update(patch)
                RunResult.from_dict(data).verify_against(run)
        other = run_dict()
        other["title"] = "Another run"
        with self.assertRaises(ContractError):
            RunResult.from_dict(result_dict()).verify_against(Run.from_dict(other))

    def test_unknown_cost_is_never_zero(self) -> None:
        data = result_dict()
        data["economics"]["successes"] = 0
        self.rejects("cost_per_success", data)
        data["economics"]["cost_per_success_microusd"] = None
        RunResult.from_dict(data)
        data["economics"]["useful_microusd"] = 1
        self.rejects("economics", data)

    def test_verify_against_checks_receipt_evidence(self) -> None:
        run = Run.from_dict(run_dict())
        for patch in ({"value": 1}, {"path": "fields.nothing"}, {"id": "refund-9"}):
            with self.subTest(patch=patch):
                data = result_dict()
                data["receipts"][0]["evidence"][0].update(patch)
                with self.assertRaises(ContractError) as caught:
                    RunResult.from_dict(data).verify_against(run)
                self.assertIn("result.receipts[0].evidence[0]", caught.exception.path)

    def test_verify_against_checks_whose_run_it_is(self) -> None:
        run = Run.from_dict(run_dict())
        result = RunResult.from_dict(result_dict())
        for wrong in (
            replace(result, run_id="run-other"),
            replace(result, scope=replace(result.scope, project_id="other")),
            replace(result, agent=replace(result.agent, version="2.0.0")),
        ):
            with self.assertRaises(ContractError):
                wrong.verify_against(run)

    def test_rejects_a_repeated_check(self) -> None:
        data = result_dict()
        data["findings"].append(data["findings"][-1])
        self.rejects("result.findings", data)

    def test_cite_reads_the_value_from_the_run(self) -> None:
        run = Run.from_dict(run_dict())
        self.assertEqual(cite(run, Source.EFFECTS, "refund-1", "fields.amount_minor").value, 5000)
        self.assertEqual(cite(run, Source.RUN, None, "faults").value, [])
        with self.assertRaises(ContractError):
            cite(run, Source.EFFECTS, "refund-2", "fields")


if __name__ == "__main__":
    unittest.main()
