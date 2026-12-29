"""The words of a report, and the line of code that closes a gap."""

from __future__ import annotations

import json
import keyword
from typing import Any

from plotarmor.contract import canonical_json
from plotarmor.schema import ToolDef
from plotarmor.toolcert.facts import Facts, Step, is_valid


def upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def show(value: Any) -> str:
    text = canonical_json(value)
    return text if len(text) <= 60 else f"{text[:57]}..."


def not_here(check: str, reason: str, otherwise: str) -> str:
    return f'`not_applicable={{"{check}": "{reason}"}}`, if that is so. Otherwise {otherwise}'


_PYTHON = {
    "string": ("str", "text"), "integer": ("int", "a whole number"), "number": ("int, float", "a number"),
    "boolean": ("bool", "true or false"), "array": ("list", "a list"), "object": ("dict", "an object"),
}  # fmt: skip


def _wrong(name: str, rule: Any) -> str:
    """A condition for the JSON types that Python hints can express."""
    if not isinstance(rule, dict):
        return ""
    if "anyOf" in rule:
        parts = [_wrong(name, option) for option in rule["anyOf"]]
        return " and ".join(f"({part})" for part in parts) if all(parts) else ""
    if "enum" in rule:
        return f"{name} not in {tuple(rule['enum'])!r}"
    kind = rule.get("type")
    if isinstance(kind, list):
        return _wrong(name, {"anyOf": [{"type": option} for option in kind]})
    if kind == "null":
        return f"{name} is not None"
    if kind == "number":
        return f"type({name}) not in ({_PYTHON[kind][0]})"
    if not isinstance(kind, str) or kind not in _PYTHON:
        return ""
    condition = f"type({name}) is not {_PYTHON[kind][0]}"
    if kind == "array" and (inner := _wrong("item", rule.get("items"))):
        condition += f" or any({inner} for item in {name})"
    return condition


def check_line(tool: ToolDef, step: Step, rule: Any) -> str:
    """The line of Python that would have refused this call."""
    name, about = step.facts["field"], step.about
    if name not in tool.input_schema.get("properties", {}) or not name.isidentifier() or keyword.iskeyword(name):
        return ""
    if f"without {name}" in about:
        return f'if {name} is None: raise ValueError("{name} is missing")'
    where = about.removeprefix(f"a call with {name}")
    if where.startswith(".") or " without " in where:
        return ""
    rule = rule if isinstance(rule, dict) else {}
    if "enum" in rule:
        return f'if {name} not in {tuple(rule["enum"])!r}: raise ValueError("{name} is not allowed")'
    if "maximum" in rule and "above" in about:
        return f'if {name} > {rule["maximum"]}: raise ValueError("{name} is too large")'
    if "minimum" in rule and "below" in about:
        return f'if {name} < {rule["minimum"]}: raise ValueError("{name} is too small")'
    if "too short" in about or "too few" in about:
        return f'if len({name}) < {rule.get("minLength", rule.get("minItems", 1))}: raise ValueError("{name} is too short")'
    if "too long" in about:
        return f'if len({name}) > {rule.get("maxLength")}: raise ValueError("{name} is too long")'
    condition = _wrong(name, rule)
    if not condition:
        return ""
    words = _PYTHON.get(str(rule.get("type")), ("", "one of the declared types"))[1]
    if rule.get("items"):
        words = "a list of the declared item type"
    return f'if {condition}: raise ValueError("{name} must be {words}")'


def seen_schema(facts: Facts) -> str:
    """The line to paste, read from the answers. It has to be read by a person all the same."""
    answers = [
        call.result.result.value
        for step in facts.steps if is_valid(step)
        for call in step.calls if call.result and call.result.result and call.result.result.has()
    ]  # fmt: skip
    return json.dumps(_shape(answers)) if answers else "{...}"


def _shape(values: list[Any]) -> dict[str, Any]:
    kinds = {str: "string", bool: "boolean", int: "integer", float: "number", list: "array", dict: "object", type(None): "null"}
    found = sorted({kinds[type(value)] for value in values})
    if found == ["integer", "number"]:
        found = ["number"]
    if found != ["object"]:
        return {"type": found[0]} if len(found) == 1 else {"anyOf": [{"type": kind} for kind in found]}
    names = list(dict.fromkeys(name for value in values for name in value))
    fields = {name: _shape([value[name] for value in values if name in value]) for name in names}
    return {"type": "object", "properties": fields, "required": [n for n in names if all(n in v for v in values)]}
