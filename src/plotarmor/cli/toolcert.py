"""`plotarmor toolcert`: calls tools on purpose and says whether they do what they declare."""

from __future__ import annotations

import importlib
import inspect
import json
import os
import sys
from collections.abc import Callable, Mapping
from types import ModuleType
from typing import Any

from plotarmor.cli.sandbox_tools import NAMES, sandbox_tests
from plotarmor.contract import Status
from plotarmor.interfaces import Tool
from plotarmor.runtime.armor import _tool_of
from plotarmor.runtime.tools import check_function, describe
from plotarmor.toolcert import ToolCertResult, ToolTest, certify, claim, make_plan

REPORT_SCHEMA = "plotarmor.toolcert-report/v1"


class TargetError(Exception):
    """What was asked for cannot be tested. The message is for the person who typed the command."""


def main(
    target: str | None,
    sandbox: str | None,
    *,
    environment: str | None = None,
    only: str | None = None,
    plan: bool = False,
    as_json: bool = False,
    out: Callable[[str], None] = print,
) -> int:
    """Returns the exit code: 0 if every tool is certified, 1 if one is not."""
    if (target is None) == (sandbox is None):
        raise TargetError("name your tools as MODULE:NAME, or a fake system with --sandbox")
    if sandbox is not None:
        if sandbox not in NAMES:
            raise TargetError(f"there is no sandbox {sandbox!r}; choose from {', '.join(NAMES)}")
        tests = sandbox_tests(sandbox)
    else:
        assert target is not None
        module, _, name = target.partition(":")
        loaded = _load(module)
        if not name:
            out(_found(module, loaded))
            return 0
        tests = _tests(target, _named(loaded, target, name), environment)
    if only is not None:
        names = [test.tool.definition.name for test in tests]
        tests = [test for test in tests if test.tool.definition.name == only]
        if not tests:
            raise TargetError(f"there is no tool {only!r}; choose from {', '.join(names)}")
    # Before the first call, also of the first tool: one that cannot start must not leave the others half done.
    plans = [make_plan(test) for test in tests]
    said = "\n".join([plans[0].text()] if len(plans) == 1 else ["ToolCert will make these calls:", *(f"  - {p.line()}" for p in plans)])
    if plan or not as_json:
        out(said)
    if plan:
        return 0
    results = tuple(certify(test) for test in tests)
    status = claim(results).status
    if as_json:
        report = {"schema_version": REPORT_SCHEMA, "status": status, "results": [r.to_dict() for r in results]}
        out(json.dumps(report, indent=2, allow_nan=False))
    else:
        out("\n" + _text(results))
    return 0 if status is Status.MET else 1


def _text(results: tuple[ToolCertResult, ...]) -> str:
    if len(results) == 1:
        return results[0].text()
    good = [result for result in results if result.certified]
    parts = [result.text() for result in results if not result.certified]
    if good:
        parts.append("\n".join(f"{result.tool.name}, version {result.tool.version}: CERTIFIED" for result in good))
    parts.append(f"{len(good)} of {len(results)} tools are certified. See all checks of one with --tool NAME.")
    return "\n\n".join(parts)


# --- Finding the tools -------------------------------------------------------------------------------


def _load(name: str) -> ModuleType:
    folder = os.getcwd()
    if folder not in sys.path:
        sys.path.insert(0, folder)  # as `python -m` does
    try:
        return importlib.import_module(name)
    except Exception as exc:
        raise TargetError(f"cannot import {name}: {type(exc).__name__}: {exc}") from exc


def _named(module: ModuleType, target: str, name: str) -> Any:
    found: Any = module
    for part in name.split("."):
        if not hasattr(found, part):
            raise TargetError(f"{target}: there is no {part!r}")
        found = getattr(found, part)
    return found


def _tests(target: str, found: Any, environment: str | None) -> list[ToolTest]:
    """From a ToolTest, a tool, a function, a collection of these, or a function that returns one."""
    if isinstance(found, ToolTest):
        return [found]
    if isinstance(found, Mapping):
        found = list(found.values())
    if isinstance(found, (list, tuple)):
        tests = [test for item in found for test in _tests(target, item, environment)]
        if not tests:
            raise TargetError(f"{target} holds no tools")
        return tests
    tool = _tool(found)
    if tool is None and callable(found) and _makes_tests(found):
        return _tests(target, found(), environment)
    if tool is None:
        raise TargetError(f"{target} is no ToolTest, tool or function")
    if environment is None:
        raise TargetError(
            f"{tool.definition.name}: ToolCert makes real calls. Say where: --environment sandbox or "
            "--environment test. Or give it a ToolTest, as docs/toolcert.md shows"
        )
    return [ToolTest(tool=tool, environment=environment)]


def _makes_tests(function: Any) -> bool:
    """Its return type says ToolTest, so it is no tool."""
    return "ToolTest" in str(getattr(function, "__annotations__", {}).get("return", ""))


def _tool(found: Any) -> Tool | None:
    known = _tool_of(found)
    if known is not None or not inspect.isroutine(found) or _makes_tests(found):
        return known
    check_function(found)
    return describe(found, {})


def _found(name: str, module: ModuleType) -> str:
    """The tools and tests in a module, and what their definitions do not say. Plain functions count
    only if there is nothing else: most are helpers."""
    lines, plain = [], []
    for attribute, value in vars(module).items():
        if attribute.startswith("_"):
            continue
        own = inspect.isfunction(value) and value.__module__ == module.__name__
        if isinstance(value, ToolTest):
            lines.append(f"  {name}:{attribute}  a test of {value.tool.definition.name}")
        elif (known := _tool_of(value)) is not None:
            lines.append(f"  {name}:{attribute}  a tool that {_gaps(known)}")
        elif own and _makes_tests(value):
            lines.append(f"  {name}:{attribute}  makes tests")
        elif own:
            plain.append((attribute, value))
    if not lines:
        lines = [f"  {name}:{a}  a function that {_gaps(describe(value, {}))}" for a, value in plain]
    if not lines:
        raise TargetError(f"{name} has no tools")
    return "\n".join([f"Found in {name}:", *lines])


def _gaps(tool: Tool) -> str:
    definition = tool.definition
    gaps = [
        field
        for field, missing in (
            ("side_effect", definition.side_effect == "unknown"),
            ("output_schema", definition.output_schema is None),
            ("timeout_ms", definition.timeout_ms is None),
            ("idempotency", definition.writes and definition.idempotency == "unknown"),
            ("identity_fields", definition.writes and not definition.item_identity_fields),
            ("read_back", definition.writes and definition.read_back is None),
        )
        if missing
    ]
    return f"does not declare {', '.join(gaps)}" if gaps else "is declared"
