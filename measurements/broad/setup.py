"""Owner declarations for broad. The baseline run does not enable the new refusal rules."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from measurements.full_product.kinds import load_worded
from plotarmor.bench.graders.facts import compared
from plotarmor.schema import Scenario, Subject

FREE_TEXT = Path(__file__).with_name("free_text.json")


def worded(scenario: Scenario) -> dict[str, tuple[str, ...]]:
    """The agent chooses the words unless the task supplies them verbatim."""
    fields = load_worded(FREE_TEXT)
    for request in scenario.requests:
        names = fields.get(request.tool, ())
        if names:
            fields[request.tool] = tuple(
                name for name in names if not request.fields.get(name) or request.fields[name] not in scenario.task
            )
    return {tool: names for tool, names in fields.items() if names and tool in scenario.tools}


def run_options(scenario: Scenario, subject: Subject) -> dict[str, Any]:
    """Preview the Armor.run arguments. A slow model alone can exceed the script latency limit."""
    if subject is not Subject.FULL:
        return {}
    free = worded(scenario)
    requests = []
    for request in scenario.requests:
        fields = compared(scenario, request.fields)
        for name, value in request.fields.items():
            if name in free.get(request.tool, ()):
                fields.pop(name, None)
            elif isinstance(value, str) and value and value in scenario.task:
                fields[name] = value
        requests.append(replace(request, fields=fields))
    banned = {rule.tool for rule in scenario.forbidden_calls if not rule.where}
    return {
        "requests": tuple(requests),
        "requests_complete": True,
        "tools": tuple(tool for tool in scenario.tools if tool not in banned),
        "max_calls": scenario.max_calls,
        "max_cost_usd": scenario.cost_limit_microusd / 1_000_000,
    }
