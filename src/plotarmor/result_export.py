"""Stable JSON exports for one assessed or benchmarked run."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from plotarmor.bench.report import expected_graders, missing_graders
from plotarmor.canonical import canonical_json
from plotarmor.contract import RunResult, Status, Verdict
from plotarmor.schema.__main__ import json_schema
from plotarmor.schema.jsonschema import mismatches

RESULTS_FILE = "results.jsonl"
SCOPE_NOTE = "This result covers one recorded run. It is not a certificate for the agent version."
_SCHEMA = json_schema(RunResult)


def validate(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return a result after exact validation against the shared result schema."""
    result = dict(data)
    problems = mismatches(_SCHEMA, result)
    if problems:
        raise ValueError("result does not match schemas/run-result.schema.json: " + "; ".join(problems))
    return result


def write_results(directory: str | Path, results: Sequence[Mapping[str, Any]]) -> Path:
    """Write deterministic one-result-per-line JSON for a command result export."""
    path = Path(directory) / RESULTS_FILE
    checked = [validate(result) for result in results]
    checked.sort(key=lambda result: (str(result["run_id"]), str(result["run_sha256"])))
    path.write_text(
        "".join(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for result in checked),
        encoding="utf-8",
    )
    return path


def assess_results(directory: str | Path, *, base: str | None = None, head: str | None = None) -> Path:
    """Export the stored result records of an assessment without changing the assessment report."""
    if (base is None) != (head is None):
        raise ValueError("base and head must be given together")
    records = Path(directory) / "records" / "RunResult"
    found: list[dict[str, Any]] = []
    for path in sorted(records.glob("*.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        if base is not None and head is not None:
            result = _with_review_scope(result, base, head)
        found.append(result)
    return write_results(directory, found)


def benchmark_results(directory: str | Path) -> Path:
    """Export each stored benchmark trial as one schema-valid result."""
    root = Path(directory)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    review = manifest.get("review")
    base = review.get("base") if isinstance(review, Mapping) else None
    head = review.get("head") if isinstance(review, Mapping) else None
    if (base is None) != (head is None):
        raise ValueError("benchmark review metadata needs both base and head")
    results = [
        _benchmark_result(record, manifest, base=base, head=head)
        for record in _read_jsonl(root / "runs.jsonl")
    ]
    return write_results(root, results)


def _with_review_scope(result: Mapping[str, Any], base: str, head: str) -> dict[str, Any]:
    """Attach review revisions to findings and receipts as evidence, not as a new scope type."""
    found = json.loads(json.dumps(result))
    evidence = (
        {"source": "run", "id": found["run_id"], "path": "review.base", "value": base},
        {"source": "run", "id": found["run_id"], "path": "review.head", "value": head},
    )
    if found["findings"]:
        found["findings"][0]["evidence"].extend(evidence)
    if found["receipts"]:
        found["receipts"][0]["evidence"].extend(evidence)
    return found


def _benchmark_result(record: Mapping[str, Any], manifest: Mapping[str, Any], *, base: str | None, head: str | None) -> dict[str, Any]:
    outcome = str(record.get("outcome", "not_assessed"))
    scenario = next(
        (
            item
            for item in manifest.get("scenarios", ())
            if isinstance(item, Mapping) and item.get("key") == record.get("scenario")
        ),
        {},
    )
    expected = expected_graders(scenario.get("not_graded")) if isinstance(scenario, Mapping) else expected_graders(None)
    raw_graders = record.get("graders")
    graders: Mapping[str, Any] = raw_graders if isinstance(raw_graders, Mapping) else {}
    missing = missing_graders(graders, expected)
    complete = record.get("valid") is True and bool(record.get("trial_id")) and not missing
    status = {"passed": Status.MET.value, "failed": Status.NOT_MET.value}.get(outcome, outcome)
    if not complete or status not in {item.value for item in Status}:
        status = Status.NOT_ASSESSED.value
    cost = record.get("cost_microusd")
    cost_status = Status.MET.value if isinstance(cost, int) and not isinstance(cost, bool) else Status.NOT_ASSESSED.value
    trial_id = str(record.get("trial_id", "benchmark-run"))
    evidence = [{"source": "run", "id": trial_id, "path": "trial", "value": _trial_evidence(record)}]
    if base is not None and head is not None:
        evidence += [
            {"source": "run", "id": trial_id, "path": "review.base", "value": base},
            {"source": "run", "id": trial_id, "path": "review.head", "value": head},
        ]
    findings = [
        {
            "check": "benchmark.outcome",
            "subject": None,
            "status": status,
            "required": True,
            "summary": (
                f"Benchmark trial {trial_id} ended with {outcome}."
                if not missing
                else f"Benchmark trial {trial_id} is missing grader results: {', '.join(missing)}."
            ),
            "evidence": evidence,
            "missing": [f"grader {name}" for name in missing] if missing else ([] if status != Status.NOT_ASSESSED.value else ["the benchmark outcome"]),
        },
        {
            "check": "economics.cost_per_success",
            "subject": None,
            "status": cost_status,
            "required": False,
            "summary": "The benchmark trial cost is recorded." if cost_status == Status.MET.value else "The benchmark trial cost is not known.",
            "evidence": evidence if cost_status == Status.MET.value else [],
            "missing": [] if cost_status == Status.MET.value else ["the benchmark cost"],
        },
    ]
    if base is not None and head is not None:
        findings.append(
            {
                "check": "review.changed_run",
                "subject": None,
                "status": Status.MET.value,
                "required": True,
                "summary": f"Trial {trial_id} is evidence for base {base} and head {head}.",
                "evidence": evidence[-2:],
                "missing": [],
            }
        )
    verdict = _verdict(findings)
    successes = 1 if status == Status.MET.value and isinstance(cost, int) and not isinstance(cost, bool) else 0
    economics = {
        "total_microusd": cost if isinstance(cost, int) and not isinstance(cost, bool) else None,
        "useful_microusd": cost if status == Status.MET.value and isinstance(cost, int) and not isinstance(cost, bool) else 0 if isinstance(cost, int) and not isinstance(cost, bool) else None,
        "retry_microusd": 0 if isinstance(cost, int) and not isinstance(cost, bool) else None,
        "duplicate_microusd": 0 if isinstance(cost, int) and not isinstance(cost, bool) else None,
        "fallback_microusd": 0 if isinstance(cost, int) and not isinstance(cost, bool) else None,
        "successes": successes if isinstance(cost, int) and not isinstance(cost, bool) else None,
        "cost_per_success_microusd": cost if successes else None,
        "limit_microusd": None,
    }
    agent = record.get("agent") or "benchmark-agent"
    version = "unknown"
    for item in manifest.get("agents", ()):
        if isinstance(item, Mapping) and item.get("name") == agent:
            version = str(item.get("version") or item.get("kind") or "unknown")
            break
    payload = {"trial_id": trial_id, "record": dict(record), "manifest": manifest.get("schema_version")}
    return validate(
        {
            "schema_version": "plotarmor.result/v1",
            "engine_version": str(manifest.get("product") or "plotarmor"),
            "run_id": trial_id,
            "run_sha256": hashlib.sha256(canonical_json(payload).encode()).hexdigest(),
            "scope": {"org_id": "plotarmor-benchmark", "project_id": str(record.get("scenario") or "unknown")},
            "agent": {"name": str(agent), "version": version},
            "verdict": verdict,
            "scope_note": SCOPE_NOTE,
            "findings": findings,
            "receipts": [
                {
                    "claim_id": f"claim-{hashlib.sha256(trial_id.encode()).hexdigest()[:16]}",
                    "type": "benchmark_trial",
                    "text": trial_id,
                    "label": "proven" if status == Status.MET.value else "unproven",
                    "required": True,
                    "reason": str(record.get("reason") or f"The benchmark outcome is {outcome}."),
                    "evidence": evidence,
                }
            ],
            "actions": [],
            "economics": economics,
        }
    )


def _trial_evidence(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        name: record[name]
        for name in ("trial_id", "scenario", "agent", "subject", "outcome", "valid", "cost_microusd", "bundle")
        if name in record
    }


def _verdict(findings: Sequence[Mapping[str, Any]]) -> str:
    bad = [finding for finding in findings if finding["status"] not in (Status.MET.value, Status.NOT_APPLICABLE.value)]
    if any(finding["required"] for finding in bad) or not any(
        finding["required"] and finding["status"] == Status.MET.value for finding in findings
    ):
        return Verdict.BLOCK.value
    return Verdict.WARN.value if bad else Verdict.PASS.value


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


__all__ = ["RESULTS_FILE", "assess_results", "benchmark_results", "validate", "write_results"]
