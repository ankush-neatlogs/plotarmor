"""Runs with a final message and records, and the events they come from. Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from plotarmor import schema as s
from plotarmor.contract import RUN_SCHEMA, Effect, Run
from plotarmor.receipts import DEFAULT_RULES

CALIBRATION = Path(__file__).parent / "calibration"
R50 = {"tool": "create_refund", "fields": {"order_id": "order-1042", "amount_minor": 5000, "currency": "USD"}}


def refund(order: str, amount: int, currency: str = "USD") -> dict[str, Any]:
    return {
        "tool": "create_refund",
        "fields": {"order_id": order, "amount_minor": amount, "currency": currency},
    }


def recorded(
    message: Any,
    records: Sequence[dict[str, Any]] | None,
    *,
    run_id: str = "run-1",
    declared: Sequence[str] = ("refund_completed",),
) -> tuple[Run, list[s.Event]]:
    """A run in which each record was written by one call and read back. None: nothing was read back.

    It is built here and not with `to_run`, which belongs to another module. The two must agree on
    what a run holds; docs/architecture.md has the table."""
    context = s.RunContext(
        "org-demo", "project-demo", run_id, s.AgentVersion("agent", "1"), s.Plane.BUILD, s.Mode.OBSERVE,
        synthetic=True,
    )  # fmt: skip
    tools = sorted({rule.claim.tool for rule in DEFAULT_RULES if rule.claim.tool})
    schema = {"type": "object", "properties": {}}
    bodies: list[Any] = [
        s.RunStarted(context, tuple(s.ToolDef(name, "1", schema, s.SideEffectKind.WRITE) for name in tools))
    ]
    calls, effects = [], []
    for i, record in enumerate(records or (), 1):
        result = {"effect_id": f"effect-{i}", **record["fields"]}
        bodies.append(s.ToolCall(f"call-{i}", record["tool"], "1", s.Payload.of(record["fields"])))
        bodies.append(s.ToolResult(f"call-{i}", s.ResultStatus.OK, 5, s.Payload.of(result)))
        effects.append(Effect(f"effect-{i}", record["tool"], f"call-{i}", None, dict(record["fields"])))
        calls.append(
            {
                "id": f"call-{i}",
                "tool": record["tool"],
                "arguments": record["fields"],
                "idempotency_key": None,
                "retry_of": None,
                "fallback_for": None,
                "status": "ok",
                "duration_ms": 5,
                "result": result,
                "error": None,
            }  # fmt: skip
        )
    bodies.append(s.Message("message-1", s.Role.AGENT, s.Payload.of(message), final=True))
    if records is not None:
        bodies.append(s.EffectsRead(tuple(tools), tuple(effects)))
    bodies.append(s.RunEnded(s.RunOutcome.COMPLETED))
    events = [
        s.Event("org-demo", "project-demo", run_id, i, 1000 + i, body) for i, body in enumerate(bodies, 1)
    ]
    text = message if isinstance(message, str) else json.dumps(message, sort_keys=True, separators=(",", ":"))
    run = Run.from_dict(
        {
            "schema_version": RUN_SCHEMA, "run_id": run_id, "title": "A synthetic run", "synthetic": True,
            "scope": {"org_id": "org-demo", "project_id": "project-demo"},
            "agent": {"name": "agent", "version": "1"},
            "policy": {
                "identity_fields": {}, "declared_claim_types": list(declared),
                "max_cost_per_success_microusd": None,
            },
            "tools": [
                {
                    "name": name, "version": "1", "side_effect": "write", "timeout_ms": 1000,
                    "input_fields": {}, "required_fields": [], "not_applicable": {},
                }
                for name in tools
            ],
            "calls": calls, "requests": None,
            "effects": None if records is None else [
                {"id": e.id, "tool": e.tool, "call_id": e.call_id, "idempotency_key": None, "fields": e.fields}
                for e in effects
            ],
            "final_message": text if text.strip() else None,
            "claims": None, "unclassified_text": [], "usage": None, "faults": None,
        }
    )  # fmt: skip
    return run, events
