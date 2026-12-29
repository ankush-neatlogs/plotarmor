"""Replays a stored trial, in two ways.

Grading again reads the stored ledger and must give the stored grades exactly. It needs no agent
and no model.

Running again builds the same agent from the bundle, a scripted one from its habit and a model agent
from its recorded answers, gives it a new world from the stored scenario, and must come to the same
verdict. Times and ids differ between two runs, so the verdict is compared, not every byte.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from plotarmor.bench import bundle, habits
from plotarmor.bench.graders import RULES_VERSION, grade
from plotarmor.bench.live import RECORDING, replayed_agent
from plotarmor.bench.runner import settle
from plotarmor.bench.trial import admission, receipt_evidence, run_one
from plotarmor.contract import Status
from plotarmor.interfaces import AgentAdapter
from plotarmor.schema import (
    BeforeWriteDecision,
    EffectsRead,
    Event,
    Mode,
    PriceTable,
    RunEnded,
    RunStarted,
    Subject,
    sha256_of,
)
from plotarmor.toolcert import ToolCertResult


class OtherRules(Exception):
    """The trial was graded by other rules than these, so its grades cannot be compared with a new
    grading. The message says which rules, and what to do."""


def rules_of(directory: str | Path) -> str | None:
    """The version of the rules that graded the stored trial. None if its grades do not say."""
    try:
        grades = json.loads((Path(directory) / "grades.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    found = grades.get("rules_version") if isinstance(grades, dict) else None
    return found if isinstance(found, str) else None


def comparable(directory: str | Path) -> None:
    """Raise OtherRules unless the rules of today graded the stored trial."""
    was = rules_of(directory)
    if was != RULES_VERSION:
        raise OtherRules(
            f"It was graded by the rules {was or 'of an unknown version'}, and these are {RULES_VERSION}. They do not make the same "
            "checks, so the stored grades are not comparable with a new grading, and nothing was compared. "
            "Replay it with the code that graded it, or run the trial again."
        )


def verdict_of(grades: Mapping[str, Any]) -> dict[str, Any]:
    """What two runs of the same trial must agree on: every outcome, count and source."""
    return {
        "outcome": grades["outcome"],
        "graders": dict(grades["graders"]),
        "source": grades["source"],
        "checks": [(c["rule"], c["outcome"], c["count"], c["source"]) for c in grades["checks"]],
        "measures": dict(grades["measures"]),
        "claims": [(c["type"], c["label"], c["quote"]["text"]) for c in grades["claims"]],
    }


def regrade(directory: str | Path) -> list[str]:
    """Grade the stored ledger again. Returns the differences from the stored grades: none is a
    replay that holds. Raises BundleError for a bundle that is not complete, and OtherRules for one
    that other rules graded: its differences would be those of the rules, not of the trial."""
    # First the rules: a bundle that other rules graded may also lack what today's bundles hold.
    comparable(directory)
    stored = bundle.read(directory)
    again = grade(stored.scenario, stored.ledger).to_dict()
    again = settle(again, stored.manifest["subject"], stored.unfired)
    return _differences(_plain(stored.grades), _plain(again)) + _product(stored)


def _product(stored: bundle.Bundle) -> list[str]:
    """Replay the product evidence separately. The graders have only the ledger."""
    subject = stored.manifest["subject"]
    if subject not in (Subject.GUARD, Subject.FULL):
        return []
    proof = stored.plotarmor
    if not isinstance(proof, dict):
        return ["plotarmor.json has no evidence"]
    try:
        tests = [ToolCertResult.from_dict(item) for item in proof["toolcert"]]
        for test in tests:
            test.verify()
        tools = stored.manifest["inputs"]["tools"]
        status = admission(tests, tools)
        lines = (stored.path / "events.jsonl").read_text(encoding="utf-8").splitlines()
        events = tuple(Event.from_dict(json.loads(line)) for line in lines)
        if proof["run_id"] != (events[0].run_id if events else None):
            return ["plotarmor.json belongs to another trial"]
        if proof["admission"] != status.value:
            return ["ToolCert admission does not follow from the probe events"]
        if status is not Status.MET:
            if events or stored.grades["outcome"] != "not_assessed" or stored.grades["source"] != "benchmark":
                return ["the trial ran or counted without ToolCert admission"]
        else:
            start = events[0].body if events else None
            if not isinstance(start, RunStarted) or start.context.mode is not Mode.GUARD:
                return ["the trial has no record of the Shield"]
            if sha256_of([tool.to_dict() for tool in start.tools]) != tools:
                return ["the trial used different tools than ToolCert tested"]
            end = events[-2].body if len(events) >= 3 else None
            if not isinstance(end, RunEnded) or end.lost_events or not isinstance(events[-1].body, EffectsRead):
                return ["the trial has no complete record of its end and read-back"]
            if any(e.seq != i or e.run_id != start.context.run_id for i, e in enumerate(events, 1)):
                return ["the trial events have gaps or belong to another run"]
            if start.context.agent.to_dict() != stored.manifest["agent"]:
                return ["the trial events belong to a different agent"]
        expected = receipt_evidence(stored.scenario, events) if subject == Subject.FULL and events else None
        return _differences(proof["receipts"], expected, "receipts")
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
        return [f"cannot verify the product evidence: {error}"]


def rerun(directory: str | Path) -> list[str] | None:
    """Run the trial again and compare the verdicts. None if this agent cannot be built again.
    Raises OtherRules as `regrade` does."""
    # First the rules: a bundle that other rules graded may also lack what today's bundles hold.
    comparable(directory)
    stored = bundle.read(directory)
    if problems := _product(stored):
        return problems
    agent = _agent(stored)
    if agent is None:
        return None
    prices = None if stored.manifest["prices"] is None else PriceTable.from_dict(stored.manifest["prices"])
    work = Path(tempfile.mkdtemp(prefix="plotarmor-replay-"))
    try:
        event_lines = (stored.path / "events.jsonl").read_text(encoding="utf-8").splitlines()
        ask_before = any(
            isinstance(Event.from_dict(json.loads(line)).body, BeforeWriteDecision)
            for line in event_lines
        )
    except (OSError, ValueError, TypeError):
        ask_before = False
    try:
        done = run_one(
            stored.scenario,
            agent,
            stored.manifest["subject"],
            work,
            prices=prices,
            repeat=stored.manifest["repeat"],
            deadline_ms=stored.manifest["deadline_ms"],
            ask_before="ask" if ask_before else None,
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    again = settle(grade(stored.scenario, done.ledger).to_dict(), stored.manifest["subject"], done.unfired)
    found = _differences(_plain(verdict_of(stored.grades)), _plain(verdict_of(again)))
    changed = [name for name, value in done.inputs.items() if stored.manifest["inputs"].get(name) != value]
    return found + [f"the input {name} is not what it was" for name in sorted(changed)]


def _agent(stored: bundle.Bundle) -> AgentAdapter | None:
    how = stored.agent
    if how.get("kind") == "scripted" and how.get("habit") in habits.BY_NAME:
        return habits.ScriptedAgent(habits.BY_NAME[how["habit"]], stored.scenario)
    if (stored.path / RECORDING).is_file():
        return replayed_agent(stored.path / RECORDING)
    return None


def _plain(value: Any) -> Any:
    return json.loads(json.dumps(value))


def _differences(stored: Any, again: Any, path: str = "") -> list[str]:
    if isinstance(stored, dict) and isinstance(again, dict):
        found = []
        for key in sorted(stored.keys() | again.keys()):
            where = f"{path}.{key}" if path else str(key)
            if key not in stored or key not in again:
                found.append(f"{where} is only in the {'stored' if key in stored else 'new'} result")
            else:
                found += _differences(stored[key], again[key], where)
        return found
    if isinstance(stored, list) and isinstance(again, list) and len(stored) == len(again):
        return [d for i, (left, right) in enumerate(zip(stored, again)) for d in _differences(left, right, f"{path}[{i}]")]
    return [] if stored == again and type(stored) is type(again) else [f"{path}: stored {stored!r}, now {again!r}"]
