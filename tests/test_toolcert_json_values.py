"""JSON knows true and 1 as two values, and Python takes them for one. ToolCert must not.

Each test has a tool for which the wrong comparison gives the wrong answer, beside the same tool with 2 in
place of true, for which the answer is known to be right.
"""

from __future__ import annotations

import unittest
from collections.abc import Mapping
from typing import Any

from plotarmor.contract import Status
from plotarmor.interfaces import FoundEffect, Tool
from plotarmor.schema import Pagination, ReadBack, SideEffectKind, ToolDef
from plotarmor.toolcert import certify

LINE = {"type": ["integer", "boolean", "string"]}


def closed(**properties: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def status(check: str, tool: Tool, **settings: Any) -> Status:
    result = certify(tool, environment="test", **settings)
    return next(c.status for c in result.checks if c.check == f"toolcert.{check}")


class Rows:
    """A tool that adds a row for a line, and lists the rows of a line."""

    def __init__(self, replayed: Any = None) -> None:
        self.rows: list[dict[str, Any]] = []
        self.replayed = replayed  # what the lookup gives as the number of the answer, if not the real one

    def put(self, line: Any, number: Any) -> dict[str, Any]:
        self.rows.append({"id": f"row-{len(self.rows) + 1}", "line": line, "number": number})
        return dict(self.rows[-1])

    def find(self, identity: Mapping[str, Any]) -> list[FoundEffect]:
        line = identity["line"]
        mine = [row for row in self.rows if type(row["line"]) is type(line) and row["line"] == line]
        changed = {} if self.replayed is None else {"number": self.replayed}
        return [FoundEffect(row["id"], row, {**row, **changed}) for row in mine]

    def tool(self) -> Tool:
        definition = ToolDef(
            "put_row", "1", closed(line=LINE, number=LINE), SideEffectKind.WRITE,
            output_schema=closed(id={"type": "string"}, line=LINE, number=LINE), timeout_ms=1000,
            identity_fields=("line",), content_fields=("number",), effect_id_field="id", read_back=ReadBack(0),
        )  # fmt: skip
        return Tool(definition, self.put, self.find)


class JsonValuesTest(unittest.TestCase):
    def test_a_read_that_changes_one_to_true_has_written(self) -> None:
        for before, after in ((1, 2), (1, True), (0, False), ([1], [True])):
            with self.subTest(before=before, after=after):
                record = {"id": "row-1", "seen": before}

                def look(line: Any, record: dict[str, Any] = record, after: Any = after) -> dict[str, Any]:
                    record["seen"] = after
                    return {"line": line}

                tool = Tool(ToolDef("look", "1", closed(line=LINE), SideEffectKind.READ, timeout_ms=1000), look)
                state = {"rows": [record]}
                found = status("side_effect", tool, examples=[{"line": 5}], state=lambda state=state: state)
                self.assertIs(found, Status.NOT_MET)

    def test_a_lookup_that_answers_true_for_one_is_wrong(self) -> None:
        for replayed, expected in ((1, Status.MET), (1.0, Status.MET), (2, Status.NOT_MET), (True, Status.NOT_MET)):
            with self.subTest(replayed=replayed):
                tool = Rows(replayed).tool()
                self.assertIs(status("read_back", tool, examples=[{"line": "a", "number": 1}]), expected)

    def test_a_good_tool_stays_good_if_one_example_says_one_and_another_true(self) -> None:
        for other in (2, True):
            for check in ("read_back", "timeout"):
                with self.subTest(check, other=other):
                    lines = [{"line": 1, "number": 5}, {"line": other, "number": 5}, {"line": 1, "number": 6}]
                    self.assertIs(status(check, Rows().tool(), examples=lines), Status.MET)

    def test_a_list_does_not_go_in_a_circle_if_a_cursor_is_true_after_one(self) -> None:
        for second in (2, True):
            with self.subTest(second=second):

                def listing(cursor: Any = None, second: Any = second) -> dict[str, Any]:
                    if cursor is None:
                        return {"items": ["a"], "next": 1}
                    if cursor is second:
                        return {"items": ["c"], "next": None}
                    if cursor == 1:
                        return {"items": ["b"], "next": second}
                    raise ValueError("no such cursor")

                definition = ToolDef(
                    "list_rows", "1", {"type": "object", "properties": {"cursor": {}}}, SideEffectKind.READ,
                    timeout_ms=1000, pagination=Pagination("cursor", "next", "items"),
                )  # fmt: skip
                whole = ["a", "b", "c"]
                found = status(
                    "pagination", Tool(definition, listing), examples=[{}], all_items=lambda _, whole=whole: whole
                )
                self.assertIs(found, Status.MET)


if __name__ == "__main__":
    unittest.main()
