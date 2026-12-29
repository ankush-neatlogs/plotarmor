"""ToolCert calls a tool on purpose, and finds out whether it does what its definition says."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from plotarmor.interfaces import Tool
from plotarmor.runtime.assessment import must_be_allowed
from plotarmor.toolcert.checks import OpenPoint, assess, open_points
from plotarmor.toolcert.discovery import Discovered, from_mcp
from plotarmor.toolcert.plan import Plan, make_plan
from plotarmor.toolcert.probes import Probes
from plotarmor.toolcert.result import ToolCertResult, claim
from plotarmor.toolcert.setup import NotATestSystem, Policy, ToolTest

__all__ = [
    "Discovered",
    "NotATestSystem",
    "OpenPoint",
    "open_points",
    "Plan",
    "Policy",
    "ToolCertResult",
    "ToolTest",
    "assess",
    "certify",
    "claim",
    "from_mcp",
    "make_plan",
]


def certify(
    tool: Tool | ToolTest, *, announce: Callable[[str], None] | None = None, **settings: Any
) -> ToolCertResult:
    """Test one tool: `certify(tool, environment="sandbox", examples=[...], ...)`. `ToolTest` explains
    the settings, and can be given in place of the tool.

    It makes real calls. `announce` gets the plan as text before the first one. Raises ValueError,
    before any call, if the test cannot start.
    """
    if isinstance(tool, ToolTest):
        if settings:
            raise TypeError("the ToolTest already has its settings")
        test = tool
    else:
        if "environment" not in settings:
            raise NotATestSystem(
                f'{tool.definition.name}: say where this runs: environment="sandbox" or "test"'
            )
        test = ToolTest(tool=tool, **settings)
    # It calls the function without its wrapper.
    must_be_allowed(None, test.tool.definition.name, test.tool.function)
    plan = make_plan(test)
    if announce is not None:
        announce(plan.text())
    return ToolCertResult.of(Probes(test, plan).run())
