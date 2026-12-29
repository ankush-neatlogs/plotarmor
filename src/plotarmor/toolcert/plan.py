"""Which calls a test makes, worked out before the first one."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from plotarmor.contract import canonical_json
from plotarmor.schema import Idempotency, ToolDef
from plotarmor.schema.action import normal
from plotarmor.schema.jsonschema import mismatches
from plotarmor.toolcert.setup import ToolTest


def same_json(left: Any, right: Any) -> bool:
    """JSON distinguishes booleans from numbers, but treats 1 and 1.0 as the same number."""
    return canonical_json(left) == canonical_json(right)


class Probe(StrEnum):
    """What a step is for. The order here is the order of the test.

    Calls that must be refused come first. After the first good call, a tool such as `delete_file`
    refuses everything, and a refusal would show nothing.
    """

    INVALID = "invalid"  # arguments that break the input schema
    ODD_KEY = "odd_key"  # again with a key of a wrong type that went through: does it hold all the same?
    AUTH = "auth"  # other credentials
    FAILURE = "failure"  # the owner's calls that must fail
    FIRST = "first"  # the example
    OTHER_IDENTITY = "other_identity"  # read_back for a thing that does not exist
    REPEAT = "repeat"  # the first call again, with the same key
    OTHER_CONTENT = "other_content"  # the same key and thing, with other content
    OTHER_KEY = "other_key"
    MINIMAL = "minimal"  # only what the schema requires
    EXAMPLE = "example"  # the other examples
    EDGE = "edge"  # the example with the smallest, the largest or another allowed value
    PARALLEL = "parallel"  # one new call, twice at once
    AGAIN_LATER = "again_later"  # the first call once more, after other calls and newer keys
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
    before, after = [*_refused(test, base)], [*_special(test, base, examples)]
    middle = [*(_writes(tool, examples) if tool.writes else _reads(tool, examples))]
    # More values show more, but nobody has to raise max_effects for them.
    room = test.max_effects - sum(step.effects for step in (*before, *middle, *after))
    edges = [*_edges(tool, examples)][: min(2, max(room, 0)) if tool.writes else 6]
    steps = [*before, *middle, *edges]
    if tool.idempotency is Idempotency.KEY:
        steps += _again_later(tool, middle, test.key_lasts_ms)
    plan = Plan(tool, test.environment, (*steps, *after), test.max_effects, generated)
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
    if tool.identity_fields and tool.read_back is not None:
        yield Planned(Probe.OTHER_IDENTITY, "read_back for something that does not exist")
    again = "the same call again" + (", with the same key" if keyed else "")
    repeats = 0 if keyed or natural else 1
    yield Planned(Probe.REPEAT, again, (first,), repeats, facts={"loose_key": loose})
    elsewhere = [e for e in others if not same_json(_identity(tool, e), _identity(tool, base))]
    twice = (elsewhere[0] if elsewhere else base) if keyed or natural else None
    pair = [] if twice is None else [_keyed(tool, twice)] * 2
    mine = {"example": bool(elsewhere)}  # the owner said that it works. A second refund of one order may not
    parallel = Planned(Probe.PARALLEL, "one new call, sent twice at once", tuple(map(dict, pair)), 1, facts=mine)
    if natural and elsewhere:
        # The first call again is a repeat only as long as nothing else was said about the same thing.
        yield parallel
        yield Planned(Probe.AGAIN_LATER, "the first call again, after one about another thing", (first,))
    changed = _other_content(tool, first, others) if keyed or natural else None
    if changed is not None and not (natural and any(same_json(changed, e) for e in others)):
        about = "the same key with other content" if keyed else "the same thing with other content"
        yield Planned(Probe.OTHER_CONTENT, about, (changed,), 0 if keyed else 1)
    if keyed:
        yield Planned(Probe.OTHER_KEY, "the same call with a new key", (_keyed(tool, base),), 1)
    required = set(tool.input_schema.get("required", ()))
    minimal = {name: value for name, value in base.items() if name in required}
    optional = set(base) - set(minimal) - {tool.key_argument, loose}
    # Without a key of its own a call to a keyed tool is always minimal in one respect.
    if optional or (keyed and tool.key_argument not in required):
        if tool.key_argument in required:
            minimal = _keyed(tool, minimal)  # the key of the example may have been used in an earlier test
        yield Planned(Probe.MINIMAL, "a call with only the required fields", (minimal,), 1)
    if twice is not None and not (natural and elsewhere):
        yield parallel
    for i, example in enumerate(others, 2):
        if example is not twice:
            yield Planned(Probe.EXAMPLE, f"example {i}", (_keyed(tool, example),), 1)


def _again_later(tool: ToolDef, steps: list[Planned], lasts_ms: int | None) -> Iterator[Planned]:
    """An old key must still hold after newer ones were used, and as long as somebody says that it does."""
    first = next(step for step in steps if step.probe is Probe.FIRST).calls
    yield Planned(Probe.AGAIN_LATER, "the first call again with its old key, after newer keys", first)
    if lasts_ms:
        about = f"the first call again with its old key, {lasts_ms} ms later"
        yield Planned(Probe.AGAIN_LATER, about, first, facts={"wait_ms": lasts_ms})


def _edges(tool: ToolDef, examples: list[dict[str, Any]]) -> Iterator[Planned]:
    """The example with other allowed values. Many tools go wrong for some values only."""
    base, schema = examples[0], tool.input_schema
    paging = tool.pagination.cursor_argument if tool.pagination else None
    for name, rule in schema.get("properties", {}).items():
        if name in (tool.key_argument, paging, key_like(tool)) or name in tool.identity_fields or name not in base:
            continue
        rule, value = _resolved(rule, schema), base[name]
        values = [rule[edge] for edge in ("maximum", "minimum") if edge in rule] if isinstance(rule, dict) else []
        if isinstance(rule, dict) and "enum" in rule:
            values += rule["enum"]
        elif not values and isinstance(value, (int, float)) and not isinstance(value, bool):
            values = [value + 1]
        for other in values:
            arguments = {**base, name: other}
            if not any(same_json(example.get(name), other) for example in examples) and not mismatches(schema, arguments):
                about = f"a call with {name} {_show(other)}"
                facts = {"field": name}
                yield Planned(Probe.EDGE, about, (_keyed(tool, arguments),), 1 if tool.writes else 0, facts=facts)


def _show(value: Any) -> str:
    return repr(value) if isinstance(value, str) else str(value)


def _reads(tool: ToolDef, examples: list[dict[str, Any]]) -> Iterator[Planned]:
    yield Planned(Probe.FIRST, "the example call", (examples[0],))
    required = set(tool.input_schema.get("required", ()))
    minimal = {name: value for name, value in examples[0].items() if name in required}
    if minimal.keys() != examples[0].keys():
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


# A plain `key` counts only if a call can go without it. Otherwise it is more likely the name of a setting.
_KEY_NAMES = (
    "idempotencykey", "idempotencytoken", "idempotencyid", "dedupekey", "dedupkey", "deduplicationkey",
    "deduplicationid", "retrykey", "clienttoken", "key",
)  # fmt: skip


def key_like(tool: ToolDef) -> str | None:
    """An argument that is named like an idempotency key."""
    for name in tool.input_schema.get("properties", {}):
        plain = name.replace("_", "").replace("-", "").lower()
        data = name in (*tool.identity_fields, *tool.content_fields)
        if plain in _KEY_NAMES and not data and not (plain == "key" and name in tool.input_schema.get("required", ())):
            return name
    return None


def _identity(tool: ToolDef, arguments: Mapping[str, Any]) -> Any:
    return {name: normal(arguments.get(name)) for name in tool.identity_fields}


def _other_content(
    tool: ToolDef, first: dict[str, Any], others: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The same thing and key, with something else to say about it."""
    for example in others:
        same = same_json(_identity(tool, example), _identity(tool, first))
        if same and any(not same_json(example.get(name), first.get(name)) for name in tool.content_fields):
            key = {tool.key_argument: first[tool.key_argument]} if tool.key_argument else {}
            return {**example, **key}
    rules = tool.input_schema.get("properties", {})
    # Numbers first: another amount is still a good call, and another currency may not be.
    names = sorted(tool.content_fields, key=lambda name: not isinstance(first.get(name), (int, float)))
    for name in names:
        if name not in rules or name not in first:
            continue
        rule = _resolved(rules[name], tool.input_schema)
        allowed = rule.get("enum", ()) if isinstance(rule, dict) else ()
        for value in (*allowed, *_others(first[name])):
            changed = {**first, name: value}
            if not same_json(value, first[name]) and not mismatches(tool.input_schema, changed):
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

    It looks at each top-level field: left out, of another type, and out of its range. In the good call's
    lists and objects it also looks one level deeper.
    """
    for name in schema.get("required", ()):
        yield f"a call without {name}", name, {k: v for k, v in good.items() if k != name}
    extra = {**good, "toolcert_unknown_field": "x"}
    if mismatches(schema, extra):
        yield "a call with an unknown field", "toolcert_unknown_field", extra
    for name, rule in schema.get("properties", {}).items():
        rule = _resolved(rule, schema)
        wrong = [*_wrong_type(rule, schema), *_out_of_range(rule, schema), *_inside(rule, good.get(name), schema)]
        for about, value in wrong:
            arguments = {**good, name: value}
            if mismatches(schema, arguments):
                yield f"a call with {name}{'' if about[0] in ' .[' else ' '}{about}", name, arguments


def _wrong_type(rule: Any, root: Any) -> Iterator[tuple[str, Any]]:
    """One value of another type is enough. A decimal is the wrong value that most often slips through
    where a whole number is declared."""
    whole = {"$defs": root.get("$defs", {}), **rule} if isinstance(rule, dict) else rule
    yield from [(about, value) for about, value in _KINDS if mismatches(whole, value)][:1]
    if "integer" in types(rule, root) and "number" not in types(rule, root):
        yield "1.5, a decimal", 1.5


def types(rule: Any, root: Any) -> set[str]:
    rule = _resolved(rule, root)
    if not isinstance(rule, dict):
        return set()
    kinds = rule.get("type", ())
    out = {kinds} if isinstance(kinds, str) else set(kinds)
    return out.union(*(types(option, root) for option in rule.get("anyOf", ())))


def _inside(rule: Any, value: Any, root: Any) -> Iterator[tuple[str, Any]]:
    if not isinstance(rule, dict):
        return
    if isinstance(value, list) and value and isinstance(rule.get("items"), dict):
        for about, wrong in _wrong_type(_resolved(rule["items"], root), root):
            yield f"[0] {about}", [wrong, *value[1:]]
    if isinstance(value, dict):
        for name in rule.get("required", ()):
            yield f" without {name}", {k: v for k, v in value.items() if k != name}
        for name, inner in rule.get("properties", {}).items():
            if name in value:
                for about, wrong in _wrong_type(_resolved(inner, root), root):
                    yield f".{name} {about}", {**value, name: wrong}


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
