"""Definitions from the tool list of an MCP server.

A server says about its tools what it likes. `readOnlyHint` and the other annotations are claims, so
they are kept apart: `definition` has only what can be relied on, and `claimed` is what to hand to
ToolCert, which finds out whether it is true. For Python functions there is `runtime.tools.describe`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from plotarmor.interfaces import Tool
from plotarmor.schema import ContractError, Idempotency, SideEffectKind, ToolDef


@dataclass(frozen=True, slots=True)
class Discovered:
    """One tool of a server. `claims` maps a field of the definition to the hint behind it."""

    definition: ToolDef
    claims: Mapping[str, str]
    claimed: ToolDef
    description: str = ""

    def tool(self, call: Callable[[str, dict[str, Any]], Any], **declared: Any) -> Tool:
        """The tool to test. `call(name, arguments)` calls the server, returns the structured content,
        and raises when the server says `isError`. `declared` adds what only you can know, such as
        `timeout_ms`, and wins over a claim."""
        name = self.definition.name

        def function(**arguments: Any) -> Any:
            return call(name, arguments)

        return Tool(replace(self.claimed, **declared), function)


def from_mcp(listing: Mapping[str, Any] | Sequence[Mapping[str, Any]], version: str = "undeclared") -> list[Discovered]:
    """Read the result of `tools/list`, or its `tools`. `version` is that of the server, because MCP
    tools have none. Raises ContractError if an entry is not a tool or two have the same name."""
    tools = listing.get("tools") if isinstance(listing, Mapping) else listing
    if not isinstance(tools, Sequence) or isinstance(tools, str):
        raise ContractError("tools", "must be a list, as tools/list returns it")
    found: dict[str, Discovered] = {}
    for i, entry in enumerate(tools):
        where = f"tools[{i}]"
        if not isinstance(entry, Mapping):
            raise ContractError(where, "must be an object")
        tool = _discovered(entry, version, where)
        if tool.definition.name in found:
            raise ContractError(where, f"repeats the name {tool.definition.name!r}")
        found[tool.definition.name] = tool
    return list(found.values())


def _discovered(entry: Mapping[str, Any], version: str, where: str) -> Discovered:
    try:
        definition = ToolDef(
            name=entry.get("name"),  # type: ignore[arg-type]  # the record checks it
            version=version,
            input_schema=entry.get("inputSchema"),  # type: ignore[arg-type]
            output_schema=entry.get("outputSchema"),
            side_effect=SideEffectKind.UNKNOWN,
        )
    except ContractError as error:
        raise ContractError(where, str(error)) from error
    hints = entry.get("annotations") or {}
    values, claims = _claims(hints if isinstance(hints, Mapping) else {})
    return Discovered(definition, claims, replace(definition, **values), str(entry.get("description") or ""))


def _claims(hints: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Only what a hint says. What it leaves out stays unknown, also where MCP names a default."""
    values: dict[str, Any] = {}
    claims: dict[str, str] = {}
    if hints.get("readOnlyHint") is True:
        return {"side_effect": SideEffectKind.READ}, {"side_effect": "readOnlyHint: true"}
    if hints.get("destructiveHint") is True:
        values["side_effect"], claims["side_effect"] = SideEffectKind.DESTRUCTIVE, "destructiveHint: true"
    elif hints.get("destructiveHint") is False and hints.get("readOnlyHint") is False:
        values["side_effect"] = SideEffectKind.WRITE
        claims["side_effect"] = "readOnlyHint: false, destructiveHint: false"
    if isinstance(hints.get("idempotentHint"), bool):
        same = hints["idempotentHint"]
        values["idempotency"] = Idempotency.NATURAL if same else Idempotency.NONE
        claims["idempotency"] = f"idempotentHint: {str(same).lower()}"
    return values, claims
