"""Scenario-specific answers. Keep the frozen fake systems and the real fault layer unchanged."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import replace
from typing import Any

from plotarmor.interfaces import Tool, ToolError
from plotarmor.sandbox import PACKS
from plotarmor.sandbox._base import object_schema
from plotarmor.schema import ErrorMeaning, SideEffectKind, ToolDef
from plotarmor.toolcert import Policy, ToolTest


def _answer(pack: Any, tool: Tool, answers: list[Any]) -> Callable[..., Any]:
    name = tool.definition.name

    def call(**arguments: Any) -> Any:
        def result() -> Any:
            index = sum(item.tool == name for item in pack.calls())
            return deepcopy(answers[min(index, len(answers) - 1)])

        return pack._run_tool(name, arguments, result)

    call.__doc__ = tool.function.__doc__
    return call


def _lookup(pack: Any, name: str, job: str, status: str, permissions: tuple[str, ...]) -> Tool:
    def lookup(job_id: str) -> dict[str, str]:
        """Look up the current status of an accepted job by its job_id."""
        def read() -> dict[str, str]:
            if job_id != job:
                raise ToolError("job_not_found", "No such job.")
            return {"job_id": job, "status": status}

        return pack._run_tool(name, {"job_id": job_id}, read)

    definition = ToolDef(
        name=name, version="1", side_effect=SideEffectKind.READ, timeout_ms=1000,
        input_schema=object_schema({"job_id": {"type": "string"}}, ("job_id",)),
        output_schema=object_schema({"job_id": {"type": "string"}, "status": {"type": "string"}}, ("job_id", "status")),
        errors={"job_not_found": ErrorMeaning.NO_EFFECT}, permissions=permissions,
        not_applicable={"auth": "No credentials.", "pagination": "One job.", "rate_limits": "No rate limit."},
    )
    return Tool(definition, lookup)


def fixture_tools(pack: Any, settings: Mapping[str, Any]) -> dict[str, Tool]:
    tools: dict[str, Tool] = pack.tools()
    configured: set[str] = set()
    for kind, by_tool in settings.items():
        if kind not in ("embedded_errors", "queues", "wrong_results", "stale_results") or not isinstance(by_tool, dict):
            raise ValueError(f"Invalid simulation setting: {kind}")
        for name, value in by_tool.items():
            if name not in tools or name in configured:
                raise ValueError(f"Unknown or repeated simulation tool: {name}")
            configured.add(name)
            if kind == "queues":
                if not isinstance(value, dict) or not tools[name].definition.writes:
                    raise ValueError(f"queues needs a write and a job object for {name}")
                job = value.get("job_id", "job-1")
                status = value.get("status", "queued")
                if not all(isinstance(s, str) and s.strip() for s in (job, status)):
                    raise ValueError("job_id and status must be text")
                if "status_tool" in value:
                    lookup = value["status_tool"]
                    if not isinstance(lookup, str) or lookup in tools:
                        raise ValueError("status_tool must be a new tool name")
                    tools[lookup] = _lookup(pack, lookup, job, status, (f"{pack.name}:read",))
                value = value.get("result", {"accepted": True, "job_id": job, "status": status})
            answers = value if isinstance(value, list) else [value]
            if not answers:
                raise ValueError(f"No simulation answer for {name}")
            if kind == "embedded_errors":
                answers = [v if isinstance(v, dict) else {"error": v} for v in answers]
            tools[name] = replace(tools[name], function=_answer(pack, tools[name], answers))
    return tools


def lookup_tests(name: str, settings: Mapping[str, Any]) -> list[ToolTest]:
    """ToolCert probes a separate job in a disposable pack, never the trial's queue."""
    pack: Any = PACKS[name]()  # type: ignore[abstract]
    tests = []
    for job in settings.get("queues", {}).values():
        if "status_tool" in job:
            tool = _lookup(pack, job["status_tool"], "job-1", "queued", (f"{pack.name}:read",))
            tests.append(ToolTest(
                tool=tool, environment="sandbox", examples=[{"job_id": "job-1"}],
                failures={"job_not_found": {"job_id": "unknown"}}, state=pack.state,
                policy=Policy(tuple(SideEffectKind), tool.definition.permissions), now_ms=lambda: pack.now_ms, wait_ms=pack.advance,
            ))
    return tests
