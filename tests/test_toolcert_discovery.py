"""Definitions from an MCP tool list. Its annotations are claims that still have to be proven (TOOL-002)."""

from __future__ import annotations

import unittest
from typing import Any

from plotarmor.contract import ContractError, Status
from plotarmor.interfaces import ToolError
from plotarmor.schema import SideEffectKind
from plotarmor.toolcert import Policy, certify, from_mcp

NAME = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"], "additionalProperties": False}


def entry(name: str = "look_up", **annotations: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"name": name, "description": "Look up a user.", "inputSchema": NAME}
    return {**out, "annotations": annotations} if annotations else out


class DiscoveryTest(unittest.TestCase):
    def test_a_hint_is_a_claim_and_never_a_part_of_the_definition(self) -> None:
        cases: list[tuple[dict[str, Any], str, str]] = [
            ({}, "unknown", "unknown"),
            ({"readOnlyHint": True}, "read", "unknown"),
            ({"readOnlyHint": False}, "unknown", "unknown"),
            ({"destructiveHint": True, "idempotentHint": True}, "destructive", "natural"),
            ({"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False}, "write", "none"),
            ({"readOnlyHint": "yes"}, "unknown", "unknown"),
        ]
        for hints, side_effect, idempotency in cases:
            with self.subTest(hints):
                tool = from_mcp({"tools": [entry(**hints)]}, version="2.1")[0]
                self.assertEqual((tool.claimed.side_effect, tool.claimed.idempotency), (side_effect, idempotency))
                self.assertEqual((tool.definition.side_effect, tool.definition.idempotency), ("unknown", "unknown"))
                self.assertEqual(set(tool.claims), {n for n in ("side_effect", "idempotency") if getattr(tool.claimed, n) != "unknown"})
                self.assertEqual((tool.definition.version, tool.description), ("2.1", "Look up a user."))

    def test_toolcert_finds_out_whether_the_claim_is_true(self) -> None:
        users = {"ada": 0}

        def server(counts: bool) -> Any:
            def call(name: str, arguments: dict[str, Any]) -> Any:
                if set(arguments) != {"name"} or arguments["name"] not in users:
                    raise ToolError("not_found", "no such user")
                users["ada"] += counts
                return {"name": arguments["name"]}

            return call

        found = from_mcp([entry(readOnlyHint=True)])[0]
        for counts, status in ((False, Status.MET), (True, Status.NOT_MET)):
            with self.subTest(counts=counts):
                result = certify(
                    found.tool(server(counts), timeout_ms=5_000),
                    environment="test",
                    examples=[{"name": "ada"}],
                    state=lambda: {"users": [{"id": name, "seen": n} for name, n in users.items()]},
                    policy=Policy((SideEffectKind.READ,)),
                )
                self.assertEqual(result.check("side_effect").status, status, result.text())

    def test_a_list_that_is_no_tool_list(self) -> None:
        cases: list[tuple[Any, str]] = [
            ({}, "must be a list"),
            (["look_up"], r"tools\[0\]: must be an object"),
            ([{"name": "a.b", "inputSchema": NAME}], r"tools\[0\]"),
            ([{"name": "a"}], "input_schema"),
            ([entry(), entry()], "repeats the name 'look_up'"),
        ]
        for listing, text in cases:
            with self.subTest(text), self.assertRaisesRegex(ContractError, text):
                from_mcp(listing)


if __name__ == "__main__":
    unittest.main()
