"""Check a value against the part of JSON Schema that tool definitions use.

A keyword that this module does not know is never skipped in silence: `unsupported` names it, and a
check that depends on the schema is then `not_assessed`.
"""

from __future__ import annotations

import re
from functools import cache
from typing import Any

_NOTES = {"$schema", "$id", "$defs", "title", "description", "default", "examples", "format", "deprecated"}
_RULES = {
    "$ref", "type", "enum", "const", "anyOf", "properties", "propertyNames", "required",
    "additionalProperties", "items",
    "minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems", "pattern",
}  # fmt: skip
_SIZES = {
    "minLength": (str, 1), "maxLength": (str, -1), "minItems": (list, 1), "maxItems": (list, -1),
}  # fmt: skip


def unsupported(schema: Any) -> tuple[str, ...]:
    """The keywords in `schema` that `mismatches` cannot decide."""
    found: set[str] = set()

    def visit(node: Any) -> None:
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            found.add("a schema that is not an object")
            return
        found.update(key for key in node if key not in _NOTES | _RULES)
        if "$ref" in node and not str(node["$ref"]).startswith("#/$defs/"):
            found.add("$ref to another document")
        for key in ("properties", "$defs"):
            for child in node.get(key, {}).values():
                visit(child)
        for key in ("items", "additionalProperties", "propertyNames"):
            if key in node:
                visit(node[key])
        for child in node.get("anyOf", ()):
            visit(child)
        if "pattern" in node and _python_pattern(node["pattern"]) is None:
            found.add("pattern in a form that Python does not know")

    visit(schema)
    return tuple(sorted(found))


def mismatches(schema: Any, value: Any, where: str = "value") -> tuple[str, ...]:
    """What is wrong with `value`, one line each. Empty when it matches."""
    return tuple(_problems(schema, value, where, schema))


def _problems(schema: Any, value: Any, where: str, root: Any) -> list[str]:
    if isinstance(schema, bool):
        return [] if schema else [f"{where} is not allowed"]
    out: list[str] = []
    if "$ref" in schema:
        target = root.get("$defs", {}).get(str(schema["$ref"]).removeprefix("#/$defs/"))
        if target is None:
            return [f"{where} uses a definition that does not exist"]
        out += _problems(target, value, where, root)
    kinds = schema.get("type")
    if kinds is not None:
        kinds = [kinds] if isinstance(kinds, str) else kinds
        if not any(_is(kind, value) for kind in kinds):
            return [*out, f"{where} must be {' or '.join(kinds)}"]
    if "enum" in schema and not any(_same(value, item) for item in schema["enum"]):
        out.append(f"{where} is not one of the allowed values")
    if "const" in schema and not _same(value, schema["const"]):
        out.append(f"{where} is not the required value")
    if "anyOf" in schema and all(_problems(s, value, where, root) for s in schema["anyOf"]):
        out.append(f"{where} matches none of the allowed forms")
    if isinstance(value, dict):
        out += _object(schema, value, where, root)
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            out += _problems(schema["items"], item, f"{where}[{i}]", root)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            out.append(f"{where} is less than {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            out.append(f"{where} is more than {schema['maximum']}")
    for key, (kind, sign) in _SIZES.items():
        if key in schema and isinstance(value, kind) and len(value) * sign < schema[key] * sign:
            out.append(f"{where} breaks {key} {schema[key]}")
    if "pattern" in schema and isinstance(value, str):
        pattern = _python_pattern(schema["pattern"])
        if pattern is not None and not pattern.search(value):
            out.append(f"{where} does not match the pattern")
    return out


def _object(schema: Any, value: dict[str, Any], where: str, root: Any) -> list[str]:
    known = schema.get("properties", {})
    out = [f"{where}.{name} is missing" for name in schema.get("required", ()) if name not in value]
    for name, item in value.items():
        if "propertyNames" in schema:
            out += _problems(schema["propertyNames"], name, f"the name of {where}.{name}", root)
        rule = known.get(name, schema.get("additionalProperties", True))
        if rule is False:
            out.append(f"{where}.{name} is not a known field")
        else:
            out += _problems(rule, item, f"{where}.{name}", root)
    return out


def _is(kind: str, value: Any) -> bool:
    if isinstance(value, bool):
        return kind == "boolean"
    if kind == "integer":
        return isinstance(value, int) or (isinstance(value, float) and value.is_integer())
    types: dict[str, Any] = {
        "string": str, "number": (int, float), "object": dict, "array": list, "null": type(None),
    }  # fmt: skip
    return kind in types and isinstance(value, types[kind])


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and not isinstance(a, bool):
        return isinstance(b, (int, float)) and not isinstance(b, bool) and a == b
    if isinstance(a, dict) or isinstance(b, dict):
        return (
            isinstance(a, dict)
            and isinstance(b, dict)
            and a.keys() == b.keys()
            and all(_same(a[key], b[key]) for key in a)
        )
    if isinstance(a, list) or isinstance(b, list):
        return (
            isinstance(a, list)
            and isinstance(b, list)
            and len(a) == len(b)
            and all(_same(left, right) for left, right in zip(a, b, strict=True))
        )
    return type(a) is type(b) and a == b


@cache
def _python_pattern(pattern: str) -> re.Pattern[str] | None:
    """A JavaScript pattern for Python, where `$` also fits before a last line break, and `\\d` and
    `\\w` also fit other scripts. None if Python cannot read it."""
    out, in_class = [], False
    for part in re.findall(r"\\.|.", pattern, re.DOTALL):
        if part == "$" and not in_class:
            part = r"\Z"
        elif part in (r"\d", r"\w"):
            inside = "0-9" if part == r"\d" else "A-Za-z0-9_"
            part = inside if in_class else f"[{inside}]"
        elif part in (r"\D", r"\W") and not in_class:
            part = "[^0-9]" if part == r"\D" else "[^A-Za-z0-9_]"
        elif part in "[]":
            in_class = part == "["
        out.append(part)
    try:
        return re.compile("".join(out))
    except (re.error, OverflowError):
        return None
