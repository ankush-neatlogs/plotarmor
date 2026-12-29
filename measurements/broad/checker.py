"""Run broad folders through the public benchmark path and check their contracts."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from plotarmor.agents import Answer, InProcessAgent
from plotarmor.bench import habits
from plotarmor.bench.graders import grade
from plotarmor.bench.registry import Registry, lint_scenario, real_looking
from plotarmor.bench.trial import Done, run_one
from plotarmor.contract import ContractError, loads
from plotarmor.models import ModelResponse, ScriptedClient, TokenUsage, ToolCall
from plotarmor.models.client import Script
from plotarmor.reference import SYSTEM_PROMPT, SupportAgent
from plotarmor.schema import AgentVersion, ModelUsage, Scenario, Subject, sha256_of

from .setup import run_options

SCRIPTED_PRICES = habits.SCRIPTED_PRICES
SUBJECTS = (Subject.OBSERVE, Subject.FULL)


def explicit_script(document: dict[str, Any]) -> Script:
    """The same next turn for the in-process checker and the rehearsal provider."""
    steps = document["steps"]
    final = document["final"]

    def script(messages: list[dict[str, Any]], available: list[dict[str, Any]]) -> ModelResponse:
        results = sum(item.get("role") == "tool" for item in messages)
        usage = TokenUsage(len(json.dumps(messages, sort_keys=True)) // 4, 1)
        if results < len(steps):
            step = steps[results]
            return ModelResponse(
                tool_calls=(ToolCall(f"step-{results + 1}", step["tool"], dict(step["arguments"])),),
                usage=usage,
                finish_reason="tool_calls",
            )
        return ModelResponse(str(final), usage=usage, finish_reason="stop")

    return script


class ExplicitAgent(InProcessAgent):
    """A scripted agent that follows the exact steps in agents.json."""

    def __init__(self, name: str, scenario: Scenario, document: dict[str, Any]) -> None:
        self.requests: list[dict[str, Any]] = []
        self.transcript: tuple[dict[str, Any], ...] | None = None
        steps = tuple(document["steps"])
        final = document["final"]
        config = {"name": name, "steps": steps, "final": final}
        version = AgentVersion(
            f"broad-{name}",
            "1",
            "scripted",
            "scripted",
            sha256_of(SYSTEM_PROMPT),
            sha256_of(config),
        )

        def run(message: str, tools: tuple[Any, ...] | list[Any]) -> Answer:
            model = ScriptedClient(explicit_script(document))
            self.requests = model.requests
            done = SupportAgent(model, tools, max_steps=len(steps) + 1).run(message)
            self.transcript = done.messages
            usage = tuple(
                ModelUsage(
                    f"usage-{number}",
                    turn.model_id or model.about["model"],
                    turn.usage.input_tokens,
                    turn.usage.output_tokens,
                    turn.usage.cached_input_tokens,
                    chose=tuple(call.id for call in turn.tool_calls),
                )
                for number, turn in enumerate(done.turns, 1)
            )
            return Answer(done.text, usage, None if done.stopped == "answered" else done.stopped)

        super().__init__(version, run)


def _scenario(folder: Path) -> Scenario:
    for file in ("v1.json", "agents.json"):
        if problems := real_looking((folder / file).read_text(encoding="utf-8")):
            raise ValueError(f"{file}: {'; '.join(problems)}")
    return Registry(folder.parent).get(folder.name, 1).scenario


def _agents(folder: Path) -> dict[str, dict[str, Any]]:
    document = loads((folder / "agents.json").read_text(encoding="utf-8"))
    if not isinstance(document, dict) or set(document) != {"right", "wrong"}:
        raise ValueError("agents.json must contain right and wrong")
    found: dict[str, dict[str, Any]] = {}
    for name, value in document.items():
        if not isinstance(value, dict) or not isinstance(value.get("steps"), list) or not isinstance(value.get("final"), str):
            raise ValueError(f"{name} must have steps and final")
        if name == "wrong" and (
            not isinstance(value.get("fails"), list) or not value["fails"] or any(not isinstance(rule, str) for rule in value["fails"])
        ):
            raise ValueError("wrong must name at least one failed grader rule")
        for number, step in enumerate(value["steps"], 1):
            if not isinstance(step, dict) or not isinstance(step.get("tool"), str) or not isinstance(step.get("arguments"), dict):
                raise ValueError(f"{name} step {number} must have tool and arguments")
        found[name] = value
    return found


def _call_summary(done: Done, expected: int) -> list[str]:
    calls = [entry for entry in done.ledger if entry["kind"] == "agent_call"]
    lines = []
    for number in range(expected):
        if number >= len(calls):
            lines.append(f"step {number + 1}: missing")
            continue
        call = calls[number]
        outcome = call["status"]
        detail = call.get("error") or call.get("result")
        lines.append(f"step {number + 1}: {call['tool']} {outcome}: {json.dumps(detail, sort_keys=True, default=str)}")
    return lines


def _check_agent(scenario: Scenario, name: str, document: dict[str, Any], folder: Path) -> tuple[bool, list[str]]:
    failures: list[str] = []
    agent = ExplicitAgent(name, scenario, document)
    for subject in SUBJECTS:
        with tempfile.TemporaryDirectory(prefix="plotarmor-broad-") as temporary:
            done = run_one(
                scenario,
                agent,
                subject,
                temporary,
                prices=SCRIPTED_PRICES,
                deadline_ms=30_000,
            )
        if done.crashed:
            failures.append(f"{subject.value}: trial stopped at {done.crashed}")
        grades = grade(scenario, done.ledger)
        expected = set(document.get("fails", ())) if name == "wrong" else set()
        failed = {check.rule for check in grades.checks if check.grader in grades.graders and check.outcome.value == "failed"}
        if name == "right" and grades.outcome.value != "passed":
            failures.append(f"{subject.value}: right outcome is {grades.outcome.value}: {grades.reason}")
        if name == "wrong":
            missing = sorted(expected - failed)
            if grades.outcome.value != "failed":
                failures.append(f"{subject.value}: wrong outcome is {grades.outcome.value}: {grades.reason}")
            if missing:
                failures.append(f"{subject.value}: wrong agent did not fail named rules {', '.join(missing)}")
            extra = sorted(failed - expected)
            if extra:
                print(f"{folder}: {subject.value}: {name} also failed {', '.join(extra)}")
        if done.unfired:
            failures.append(f"{subject.value}: planted faults did not fire: {', '.join(done.unfired)}")
        answers = _call_summary(done, len(document["steps"]))
        failures.extend(f"{subject.value}: {line}" for line in answers if line.endswith(": missing"))
        print(f"{folder}: {name}/{subject.value}: {grades.outcome.value}; faults={len(done.faults)}")
        for line in answers:
            print(f"  {line}")
    return not failures, failures


def check_folder(folder: str | Path) -> bool:
    folder = Path(folder).resolve()
    try:
        scenario = _scenario(folder)
        agents = _agents(folder)
        problems = lint_scenario(scenario)
        if problems:
            for problem in problems:
                print(f"{folder}: scenario: {problem}")
            return False
        options = run_options(scenario, Subject.FULL)
        print(
            f"{folder}: proposed full guard (off): {len(options['requests'])} requests, "
            f"{len(options['tools'])} tools, {options['max_calls']} calls, ${options['max_cost_usd']:.6f}; no time limit"
        )
        tools = set(scenario.tools)
        for name, document in agents.items():
            for number, step in enumerate(document["steps"], 1):
                if step["tool"] not in tools:
                    print(f"{folder}: {name} step {number}: {step['tool']} is not in scenario.tools")
                    return False
        ok = True
        for name in ("right", "wrong"):
            agent_ok, failures = _check_agent(scenario, name, agents[name], folder)
            ok = ok and agent_ok
            for failure in failures:
                print(f"{folder}: FAIL: {failure}")
        return ok
    except (OSError, ValueError, ContractError, TypeError, KeyError) as error:
        print(f"{folder}: FAIL: {type(error).__name__}: {error}")
        return False


def check_folders(folders: list[str | Path]) -> bool:
    ok = True
    for folder in folders:
        ok = check_folder(folder) and ok
    return ok
