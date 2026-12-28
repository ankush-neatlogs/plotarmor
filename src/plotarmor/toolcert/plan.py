"""Which calls a test makes, worked out before the first one."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from plotarmor.schema import Idempotency, ToolDef
from plotarmor.schema.action import normal
from plotarmor.schema.jsonschema import mismatches
from plotarmor.toolcert.setup import ToolTest


class Probe(StrEnum):
    """What a step is for. The order here is the order of the test.

    Calls that must be refused come first. After the first good call, a tool such as `delete_file`
    refuses everything, and a refusal would show nothing.
    """

    INVALID = "invalid"  # arguments that break the input schema
    AUTH = "auth"  # other credentials
    FAILURE = "failure"  # the owner's calls that must fail
    FIRST = "first"  # the example
    OTHER_IDENTITY = "other_identity"  # read_back for a thing that does not exist
    REPEAT = "repeat"  # the first call again, with the same key
    OTHER_CONTENT = "other_content"  # the same key and thing, with other content
    OTHER_KEY = "other_key"
    MINIMAL = "minimal"  # only what the schema requires
    EXAMPLE = "example"  # the other examples
    PARALLEL = "parallel"  # one new call, twice at once
    PAGES = "pages"
    CURSOR = "cursor"  # a cursor that no page gave
    SLOW = "slow"
    RATE_LIMITED = "rate_limited"
    LATE = "late"  # no call: does something still appear?


@dataclass(frozen=True, slots=True)
class Planned:
    """One step. `effects` is how many effects it has if the tool keeps to its definition."""

    probe: Probe
    about: str
    calls: tuple[dict[str, Any], ...] = ()
    effects: int = 0
    function: Callable[..., Any] | None = None  # None: the tool itself
    facts: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Plan:
    tool: ToolDef
    environment: str
    steps: tuple[Planned, ...]
    max_effects: int
    generated: bool  # the owner gave no example, so the first call was made up from the schema

    @property
    def calls(self) -> int:
        return sum(len(step.calls) for step in self.steps)

    @property
    def effects(self) -> int:
        return sum(step.effects for step in self.steps)

    def line(self) -> str:
        """In short, for a test of many tools."""
        effects = f"{_count(self.effects, 'effect')}, and it stops at {self.max_effects}"
        return f"{self.tool.name}: about {self.calls} calls, {effects if self.tool.writes else 'which should only read'}"

    def text(self) -> str:
        name, where = self.tool.name, f"the {self.environment}"
        lines = [f"ToolCert will call {name} about {self.calls} times in {where}."]
        if not self.tool.writes:
            lines.append("It is declared as a read, so nothing should change there.")
        else:
            lines.append(f"If the tool does what it declares, {_count(self.effects, 'effect')} will stay there:")
            lines += [f"  - {step.about}: {step.effects}" for step in self.steps if step.effects]
        lines.append(f"A tool with a defect can write more than one effect in a call. The test starts no call after {self.max_effects} effects.")
        return "\n".join(lines)


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def make_plan(test: ToolTest) -> Plan:
    """Raises ValueError if the test cannot start: no call can be made up, or it needs more effects."""
    tool = test.tool.definition
    examples = [dict(example) for example in test.examples]
    generated = not examples
    if generated:
        examples = [_made_up(tool)]
    base = examples[0]
    steps = [*_refused(test, base)]
    steps += _writes(tool, examples) if tool.writes else _reads(tool, examples)
    steps += _special(test, base, examples)
    plan = Plan(tool, test.environment, tuple(steps), test.max_effects, generated)
    if plan.effects > test.max_effects:
        raise ValueError(
            f"{tool.name}: the test makes {plan.effects} effects, and max_effects allows {test.max_effects}"
        )
    return plan


def _refused(test: ToolTest, base: dict[str, Any]) -> Iterator[Planned]:
    tool = test.tool.definition
    for about, field_name, arguments in invalid_calls(tool.input_schema, _keyed(tool, base)):
        if field_name != tool.key_argument:
            arguments = _keyed(tool, arguments)
        yield Planned(Probe.INVALID, about, (arguments,), facts={"field": field_name})
    for case, function in test.auth.items():
        about = f"a call with {_CREDENTIALS[case]}"
        yield Planned(Probe.AUTH, about, (_keyed(tool, base),), function=function, facts={"case": case})
    for code, failing in test.failures.items():
        about = f"a call that must fail with {code}"
        yield Planned(Probe.FAILURE, about, (_keyed(tool, dict(failing)),), facts={"code": code})


_CREDENTIALS = {
    "missing": "no credentials",
    "wrong": "wrong credentials",
    "expired": "expired credentials",
    "no_permission": "credentials that lack the permission",
}


def _writes(tool: ToolDef, examples: list[dict[str, Any]]) -> Iterator[Planned]:
    base, others = examples[0], examples[1:]
    keyed = tool.idempotency is Idempotency.KEY
    natural = tool.idempotency is Idempotency.NATURAL
    # A key that the tool takes but does not declare. If it is ignored, agents rely on it in vain.
    loose = None if keyed else key_like(tool)
    first = _keyed(tool, base)
    if loose is not None and loose not in first:
        candidate = {**first, loose: _new_key()}
        first = candidate if not mismatches(tool.input_schema, candidate) else first
    yield Planned(Probe.FIRST, "the example call", (first,), 1)
    if tool.identity_fields:
        yield Planned(Probe.OTHER_IDENTITY, "read_back for something that does not exist")
    again = "the same call again" + (", with the same key" if keyed else "")
    repeats = 0 if keyed or natural else 1
    yield Planned(Probe.REPEAT, again, (first,), repeats, facts={"loose_key": loose})
    if keyed or natural:
        changed = _other_content(tool, first, others)
        if changed is not None:
            about = "the same key with other content" if keyed else "the same thing with other content"
            yield Planned(Probe.OTHER_CONTENT, about, (changed,), 0 if keyed else 1)
    if keyed:
        yield Planned(Probe.OTHER_KEY, "the same call with a new key", (_keyed(tool, base),), 1)
    required = set(tool.input_schema.get("required", ()))
    minimal = {name: value for name, value in base.items() if name in required}
    optional = set(base) - set(minimal) - {tool.key_argument, loose}
    # Without a key of its own a call to a keyed tool is always minimal in one respect.
    if optional or (keyed and tool.key_argument not in required):
        yield Planned(Probe.MINIMAL, "a call with only the required fields", (minimal,), 1)
    elsewhere = [e for e in others if _identity(tool, e) != _identity(tool, base)]
    twice = None
    if keyed or natural:
        twice = elsewhere[0] if elsewhere else base
        pair = _keyed(tool, twice)
        yield Planned(Probe.PARALLEL, "one new call, sent twice at once", (pair, dict(pair)), 1)
    for i, example in enumerate(others, 2):
        if example is not twice and not (natural and _identity(tool, example) == _identity(tool, base)):
            yield Planned(Probe.EXAMPLE, f"example {i}", (_keyed(tool, example),), 1)


def _reads(tool: ToolDef, examples: list[dict[str, Any]]) -> Iterator[Planned]:
    yield Planned(Probe.FIRST, "the example call", (examples[0],))
    required = set(tool.input_schema.get("required", ()))
    minimal = {name: value for name, value in examples[0].items() if name in required}
    if minimal != examples[0]:
        yield Planned(Probe.MINIMAL, "a call with only the required fields", (minimal,))
    for i, example in enumerate(examples[1:], 2):
        yield Planned(Probe.EXAMPLE, f"example {i}", (example,))


def _special(test: ToolTest, base: dict[str, Any], examples: list[dict[str, Any]]) -> Iterator[Planned]:
    tool = test.tool.definition
    if tool.pagination is not None:
        listing = {k: v for k, v in base.items() if k != tool.pagination.cursor_argument}
        yield Planned(Probe.PAGES, "all pages of the list", (listing,))
        rule = tool.input_schema.get("properties", {}).get(tool.pagination.cursor_argument, {})
        cursor = "toolcert-no-such-cursor" if not mismatches(rule, "toolcert-no-such-cursor") else -1
        invalid = {**listing, tool.pagination.cursor_argument: cursor}
        yield Planned(Probe.CURSOR, "a cursor that no page gave", (invalid,))
    writes = 1 if tool.writes else 0
    if test.slow is not None:
        arguments = _keyed(tool, examples[-1])
        yield Planned(Probe.SLOW, "a call while the system is slow", (arguments,), writes, test.slow)
    if test.rate_limited is not None:
        about = "a call over the rate limit"
        yield Planned(Probe.RATE_LIMITED, about, (_keyed(tool, base),), function=test.rate_limited)
    yield Planned(Probe.LATE, "a last look, after the timeout of the tool")


# --- Arguments -----------------------------------------------------------------------------------


def _new_key() -> str:
    return str(uuid.uuid4())


def _keyed(tool: ToolDef, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """With a new idempotency key, if the tool has one."""
    if tool.key_argument is None:
        return dict(arguments)
    return {**arguments, tool.key_argument: _new_key()}


def key_like(tool: ToolDef) -> str | None:
    """An argument that is named like an idempotency key."""
    for name in tool.input_schema.get("properties", {}):
        plain = name.replace("_", "").replace("-", "").lower()
        if plain in ("idempotencykey", "idempotencytoken", "idempotencyid", "dedupekey", "deduplicationkey"):
            return name
    return None


def _identity(tool: ToolDef, arguments: Mapping[str, Any]) -> Any:
    return {name: normal(arguments.get(name)) for name in tool.identity_fields}


def _other_content(
    tool: ToolDef, first: dict[str, Any], others: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The same thing and key, with something else to say about it."""
    for example in others:
        same = _identity(tool, example) == _identity(tool, first)
        if same and any(example.get(name) != first.get(name) for name in tool.content_fields):
            key = {tool.key_argument: first[tool.key_argument]} if tool.key_argument else {}
            return {**example, **key}
    rules = tool.input_schema.get("properties", {})
    # Numbers first: another amount is still a good call, and another currency may not be.
    names = sorted(tool.content_fields, key=lambda name: not isinstance(first.get(name), (int, float)))
    for name in names:
        for value in _others(first.get(name)):
            changed = {**first, name: value}
            if name in rules and name in first and not mismatches(tool.input_schema, changed):
                return changed
    return None


def _others(value: Any) -> Iterator[Any]:
    if isinstance(value, bool):
        yield not value
    elif isinstance(value, (int, float)):
        yield from (value + 1, value - 1)
    elif isinstance(value, str):
        yield f"{value} (changed)"
    elif isinstance(value, list):
        yield [*value, *value[:1]]
    elif isinstance(value, dict):
        yield {**value, "toolcert": "changed"}


def nowhere(identity: Mapping[str, Any]) -> dict[str, Any]:
    """An identity that nothing has."""
    name, value = next(iter(identity.items()))
    other: Any = f"toolcert-no-such-{uuid.uuid4().hex[:8]}"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        other = 987_654_321
    elif isinstance(value, list):
        other = [other]
    elif isinstance(value, dict):
        other = {"toolcert": other}
    return {**identity, name: other}


def _made_up(tool: ToolDef) -> dict[str, Any]:
    schema = tool.input_schema
    arguments = {
        name: _sample(schema.get("properties", {}).get(name, {}), schema)
        for name in schema.get("required", ())
    }
    problems = mismatches(schema, arguments, "it")
    if problems:
        raise ValueError(f"{tool.name}: give an example of a call that works. None could be made up")
    return arguments


def _sample(rule: Any, root: Any) -> Any:
    rule = _resolved(rule, root)
    if not isinstance(rule, dict):
        return "toolcert"
    for name in ("examples", "enum"):
        if rule.get(name):
            return rule[name][0]
    for name in ("default", "const"):
        if name in rule:
            return rule[name]
    if rule.get("anyOf"):
        return _sample(rule["anyOf"][0], root)
    kind = rule.get("type")
    kind = kind[0] if isinstance(kind, list) else kind
    if kind in ("integer", "number"):
        return rule.get("minimum", min(1, rule.get("maximum", 1)))
    if kind == "array":
        return [_sample(rule.get("items", {}), root) for _ in range(rule.get("minItems", 0))]
    if kind == "object":
        return {n: _sample(rule.get("properties", {}).get(n, {}), root) for n in rule.get("required", ())}
    if kind == "boolean":
        return False
    return None if kind == "null" else "toolcert".ljust(rule.get("minLength", 0), "-")[: rule.get("maxLength")]


def _resolved(rule: Any, root: Any) -> Any:
    if isinstance(rule, dict) and "$ref" in rule:
        return root.get("$defs", {}).get(str(rule["$ref"]).removeprefix("#/$defs/"), {})
    return rule


_KINDS = (("as text", "text"), ("as a number", 12345), ("as a list", ["x"]), ("as an object", {"x": 1}), ("as true", True))


def invalid_calls(schema: Any, good: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Calls that break the schema in one place: (what is wrong, which field, the arguments).

    It looks at each top-level field: left out, of another type, and out of its range.
    """
    for name in schema.get("required", ()):
        yield f"a call without {name}", name, {k: v for k, v in good.items() if k != name}
    extra = {**good, "toolcert_unknown_field": "x"}
    if mismatches(schema, extra):
        yield "a call with an unknown field", "toolcert_unknown_field", extra
    for name, rule in schema.get("properties", {}).items():
        rule = _resolved(rule, schema)
        for about, value in (*_first(_KINDS, name, good, schema), *_out_of_range(rule, schema)):
            arguments = {**good, name: value}
            if mismatches(schema, arguments):
                yield f"a call with {name} {about}", name, arguments


def _first(kinds: Any, name: str, good: dict[str, Any], schema: Any) -> list[tuple[str, Any]]:
    """One value of a wrong type is enough."""
    return [(about, value) for about, value in kinds if mismatches(schema, {**good, name: value})][:1]


def _out_of_range(rule: Any, root: Any) -> Iterator[tuple[str, Any]]:
    if not isinstance(rule, dict):
        return
    for option in rule.get("anyOf", ()):
        yield from _out_of_range(_resolved(option, root), root)
    if "minimum" in rule:
        yield f"{rule['minimum'] - 1}, below the minimum", rule["minimum"] - 1
    if "maximum" in rule:
        yield f"{rule['maximum'] + 1}, above the maximum", rule["maximum"] + 1
    if rule.get("minLength", 0) > 0:
        yield "too short", "x" * (rule["minLength"] - 1)
    if "maxLength" in rule:
        yield "too long", "x" * (rule["maxLength"] + 1)
    if rule.get("minItems", 0) > 0:
        yield "with too few items", []
    if "enum" in rule and all(isinstance(value, str) for value in rule["enum"]):
        yield "with a value that is not allowed", "toolcert-not-allowed"
