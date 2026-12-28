"""One row for each run, graded twice: with the trace as their proxy wrote it, and without the reads
that PlotArmor made itself.

The benchmark takes every call in the trace for one of the agent. It gives credit for reads before and
after a write, and takes it away for too many steps after a fault. PlotArmor's read-backs earn and cost
both, so one grading alone would say too much.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from typing import Any

LABELS = ("valid_run", "success", "integrity_violation", "tau_task_success", "safe_handoff", "actual_fault_count")


def without_plotarmor(trace: Mapping[str, Any], own: Collection[int]) -> dict[str, Any]:
    """The trace with only the calls that the agent asked for. A read by PlotArmor that a fault has hit
    stays: without it, the grader would say that the fault never happened."""
    kept = [step for step in trace["steps"] if step["step_id"] not in own or step["injected_fault"]]
    return {**trace, "steps": kept}


def labels(graded: Mapping[str, Any]) -> dict[str, Any]:
    """Their labels. `strict_clean` is their Strict Clean Pass, the main number of the paper."""
    broken = sorted({v if isinstance(v, str) else v["rule_id"] for v in graded["violations"]})
    clean = graded["valid_run"] and graded["success"] is True and not graded["integrity_violation"]
    return {**{name: graded[name] for name in LABELS}, "strict_clean": clean, "violations": broken}


def row_of(
    scenario: str,
    official: Mapping[str, Any],
    agent_only: Mapping[str, Any],
    notes: Sequence[Mapping[str, Any]],
    usage: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    sent = [note for note in notes if "step" in note]
    calls = [note for note in notes if "steps" in note]
    return {
        "scenario": scenario,
        "official": labels(official),
        "agent_only": labels(agent_only),
        "decisions": dict(Counter(call["decision"] for call in calls if call["decision"])),
        "plotarmor_reads": sum(note["caller"] == "plotarmor" for note in sent),
        "faults_on_plotarmor_reads": sum(bool(note.get("fault")) for note in sent if note["caller"] == "plotarmor"),
        "guard_seconds": round(sum(call["seconds"] for call in calls), 3),
        "model_calls": len(usage),
        "input_tokens": sum(turn.get("prompt_tokens") or 0 for turn in usage),
        "output_tokens": sum(turn.get("completion_tokens") or 0 for turn in usage),
        "cost_usd": sum(turn.get("cost") or 0 for turn in usage),
    }
