"""The JSON Schema files and Python must agree about the shape of every record.

Each valid fixture is changed in every place in many ways. A schema may only refuse what Python
refuses. What only Python refuses must be a rule that schemas/README.md names.
"""

from __future__ import annotations

import copy
import json
import re
import unittest
from collections.abc import Iterator
from typing import Any
from unittest import mock

from plotarmor.contract import ContractError
from plotarmor.schema import base
from plotarmor.schema.__main__ import PUBLISHED
from plotarmor.schema.jsonschema import mismatches
from tests.test_contracts import ROOT, json_schema, valid

GONE = object()
VALUES: tuple[Any, ...] = (
    GONE, None, True, 0, 1, 1.0, 1.5, -1, -0.0, 2**53 - 1, 2**53, float(2**53), "", " ", "\ufeff", "\x1c",
    "a", "a b", "a.b", "A-b_1", "abc\n", "x" * 129, "0" * 64, "read", "2026-01-01", [], ["a"], [1], ["a", "a"],
    [None], {}, {"a": 1}, {"": 1}, {"a b": "a"}, {"unknown": None},
)  # fmt: skip
# Rules about one value that no schema holds. The rest of schemas/README.md is about several fields.
ONLY_PYTHON = re.compile(r"with either sign|not valid Unicode|nested more than")


def places(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, item in items:
        yield (*path, key)
        yield from places(item, (*path, key))


def changed(data: Any, path: tuple[Any, ...], value: Any) -> Any:
    data = copy.deepcopy(data)
    node = data
    for key in path[:-1]:
        node = node[key]
    if value is GONE:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return data


class AgreementTest(unittest.TestCase):
    def test_every_change_of_every_fixture(self) -> None:
        count = 0
        for name, cls in PUBLISHED.items():
            schema = json_schema(name)
            seen: set[Any] = set()
            for data in valid(name):
                for path in places(data):
                    kind = (data.get("body", {}).get("kind"), *(0 if type(p) is int else p for p in path))
                    if kind in seen:
                        continue  # the same field of another item
                    seen.add(kind)
                    for value in VALUES:
                        given = changed(data, path, value)
                        by_schema = mismatches(schema, given)
                        where = f"{name} {path} = {value!r}: {by_schema}"
                        if by_schema:
                            self.assertTrue(self.error(lambda c=cls, g=given: c.from_dict(g)), where)
                        else:  # the shape alone, without the rules between fields
                            with mock.patch.object(base, "_check", lambda *_: None):
                                by_shape = self.error(lambda c=cls, g=given: base.read(c, g, "record"))
                            if by_shape:
                                self.assertRegex(by_shape, ONLY_PYTHON, where)
                        count += 1
        self.assertGreater(count, 5_000)

    def error(self, action: Any) -> str:
        try:
            action()
        except ContractError as exc:
            return str(exc)
        return ""

    def test_a_number_has_one_form(self) -> None:
        data = valid("assessment")[0]
        read = PUBLISHED["assessment"].from_dict(data | {"created_at_ms": 1.0})
        self.assertEqual(json.dumps(read.to_dict()["created_at_ms"]), "1")

    def test_the_list_of_python_rules_is_published(self) -> None:
        self.assertIn("Only Python checks", (ROOT / "schemas" / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
