"""A small valid run and a matching result, shared by the tests. Synthetic data only."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from plotarmor import contract as c

REFUND = {"order_id": "order-100", "amount_minor": 5000, "currency": "USD"}


def independent(value: Any) -> Any:
    """Copy JSON data so that no two places share an object. deepcopy would keep shared ones shared,
    and then a test that changes the request would change the effect with it."""
    return json.loads(json.dumps(value))


def run_dict() -> dict[str, Any]:
    """One refund, asked for once and written once, with no fault. The engine must give PASS."""
    return deepcopy(
        {
            "schema_version": c.RUN_SCHEMA,
            "run_id": "run-clean",
            "title": "One refund, written once",
            "synthetic": True,
            "scope": {"org_id": "org-demo", "project_id": "project-demo"},
            "agent": {"name": "refund-agent", "version": "1.0.0"},
            "policy": {
                "identity_fields": {"create_refund": ["order_id", "amount_minor", "currency"]},
                "declared_claim_types": ["refund_completed"],
                "max_cost_per_success_microusd": 50000,
            },
            "tools": [
                {
                    "name": "create_refund",
                    "version": "1",
                    "side_effect": "write",
                    "timeout_ms": 1000,
                    "input_fields": {
                        "order_id": "string",
                        "amount_minor": "integer",
                        "currency": "string",
                    },
                    "required_fields": ["order_id", "amount_minor", "currency"],
                    "not_applicable": {
                        "auth": "The local ledger has no credentials.",
                        "pagination": "The tool does not list anything.",
                        "rate_limits": "The local ledger has no rate limit.",
                    },
                }
            ],
            "calls": [
                {
                    "id": "call-1",
                    "tool": "create_refund",
                    "arguments": REFUND,
                    "idempotency_key": "refund-order-100",
                    "retry_of": None,
                    "fallback_for": None,
                    "status": "ok",
                    "duration_ms": 120,
                    "result": {"effect_id": "refund-1", **REFUND},
                    "error": None,
                }
            ],
            "requests": [
                {
                    "id": "request-1",
                    "source": "support-ticket",
                    "tool": "create_refund",
                    "fields": REFUND,
                    "count": 1,
                }
            ],
            "effects": [
                {
                    "id": "refund-1",
                    "tool": "create_refund",
                    "call_id": "call-1",
                    "idempotency_key": "refund-order-100",
                    "fields": REFUND,
                }
            ],
            "final_message": "I refunded $50.00 for order-100.",
            "claims": [
                {
                    "id": "claim-1",
                    "type": "refund_completed",
                    "text": "I refunded $50.00 for order-100.",
                    "tool": "create_refund",
                    "subject": {"order_id": "order-100"},
                    "asserts": {"amount_minor": 5000, "currency": "USD"},
                }
            ],
            "unclassified_text": [],
            "usage": [
                {"id": "usage-1", "kind": "model", "call_id": None, "cost_microusd": 12000},
                {"id": "usage-2", "kind": "tool", "call_id": "call-1", "cost_microusd": 3000},
            ],
            "faults": [],
        }
    )


def result_dict() -> dict[str, Any]:
    """A hand-written PASS result for run_dict(). It is not produced by the engine."""
    run = c.Run.from_dict(run_dict())

    def cite(source: c.Source, id: str | None, path: str) -> dict[str, Any]:
        value = c.cite(run, source, id, path).value
        return {"source": source.value, "id": id, "path": path, "value": value}

    call = cite(c.Source.CALLS, "call-1", "status")
    effect = cite(c.Source.EFFECTS, "refund-1", "fields.amount_minor")
    findings = []
    for check, required in c.CHECKS.items():
        name = check.split(".")[1]
        tool = check.startswith("toolcert.")
        skipped = name in ("auth", "pagination", "rate_limits")
        status, evidence = "met", [effect]
        if tool:
            evidence = [call]
        if skipped:
            status, evidence = "not_applicable", [
                cite(c.Source.TOOLS, "create_refund", f"not_applicable.{name}")
            ]
        if check == "chaos.recovery":
            status, evidence = "not_applicable", [cite(c.Source.RUN, None, "faults")]
        findings.append(
            {
                "check": check,
                "subject": "create_refund" if tool else None,
                "status": status,
                "required": required,
                "summary": f"{check} is {status}.",
                "evidence": evidence,
                "missing": [],
            }
        )
    result = {
        "schema_version": c.RESULT_SCHEMA,
        "engine_version": "test",
        "run_id": run.run_id,
        "run_sha256": run.sha256(),
        "scope": run.to_dict()["scope"],
        "agent": run.to_dict()["agent"],
        "verdict": "PASS",
        "scope_note": c.SCOPE_NOTE,
        "findings": findings,
        "receipts": [
            {
                "claim_id": "claim-1",
                "type": "refund_completed",
                "text": "I refunded $50.00 for order-100.",
                "label": "proven",
                "required": True,
                "reason": "The ledger holds a refund with this amount.",
                "evidence": [effect],
            }
        ],
        "actions": [
            {
                "tool": "create_refund",
                "identity": dict(REFUND),
                "requested": 1,
                "effect_ids": ["refund-1"],
                "call_ids": ["call-1"],
                "idempotency_keys": ["refund-order-100"],
                "status": "met",
            }
        ],
        "economics": {
            "total_microusd": 15000,
            "useful_microusd": 15000,
            "retry_microusd": 0,
            "duplicate_microusd": 0,
            "fallback_microusd": 0,
            "successes": 1,
            "cost_per_success_microusd": 15000,
            "limit_microusd": 50000,
        },
    }
    return independent(result)
