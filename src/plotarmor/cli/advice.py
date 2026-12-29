"""What the owner of an agent can write into their file to close what `plotarmor assess FILE` left open.

Each line can be pasted as it is, at the place that its explanation names first. What only the owner can
know has a name there, such as `asked=ASKED`, and the explanation says what to write under it. A point
that no line can close is not here: the report says what is missing.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from plotarmor.contract import Status
from plotarmor.interfaces import Tool
from plotarmor.review import CLAIMS, COST, Report, check_says
from plotarmor.runtime.assessment import OwnAssessment
from plotarmor.schema import (
    Check,
    ErrorMeaning,
    Event,
    Idempotency,
    ModelUsage,
    PayloadState,
    ResultStatus,
    SideEffectKind,
    ToolCall,
    ToolDef,
    ToolResult,
)

_KINDS = {str: "string", bool: "boolean", int: "integer", float: "number", list: "array", dict: "object", type(None): "null"}
_CLASSES = {"string": "str", "boolean": "bool", "integer": "int", "number": "int, float", "array": "list", "object": "dict",
            "null": "type(None)"}  # fmt: skip
_REASONS = {"auth": "It has no login.", "pagination": "It gives no lists.", "rate_limits": "It has no limit."}


class Advice:
    """`containers` are the lists and dicts of the file that were empty at its start and that a run
    filled. In a small file they are the test system, and so the line can name them. `wrote` says which
    tool changed one of them in its test."""

    def __init__(
        self, tools: Mapping[str, Tool], said: OwnAssessment, runs: Sequence[tuple[Sequence[Event], Report]],
        checks: Sequence[Check], tested: Sequence[Sequence[Event]], containers: Mapping[str, Any],
        wrote: Mapping[str, bool],
    ) -> None:  # fmt: skip
        self._tools = {name: tool.definition for name, tool in tools.items()}
        self._said, self._runs, self._tested = said, runs, tested
        self._events = [event for events, _ in runs for event in events]
        self._status = {(c.check.removeprefix("toolcert."), c.subject): c for c in checks if c.check.startswith("toolcert.")}
        self._open_points = {a.check for _, report in runs for a in report.answers if a.status is Status.NOT_ASSESSED}
        self._containers, self._wrote = containers, wrote
        # The place and the line, the tools that it is for, and why.
        self._found: dict[tuple[str, str], tuple[list[str], str]] = {}

    def items(self) -> list[dict[str, str]]:
        self._assessment()
        for name, tool in self._tools.items():
            self._tool(name, tool)
        self._cost()  # last: it alone never gives a BLOCK
        return [
            {"line": line, "why": f"{place.replace('{}', _and(tools))}: {why}"}
            for (place, line), (tools, why) in self._found.items()
        ]

    # --- Where ---------------------------------------------------------------------------------------

    def _add(self, place: str, line: str, why: str, tool: str = "") -> None:
        """`{}` in the place stands for the tools: the same line for several is there once."""
        tools = self._found.setdefault((place, line), ([], why))[0]
        if tool and tool not in tools:
            tools.append(tool)

    def _setting(self, path: Sequence[str], entries: Mapping[str, str], why: str) -> None:
        """Entries for a dict in armor.assessment, which may already hold others."""
        given: Any = {"says": self._said.says, "tool_tests": self._said.tool_tests, "tool_cost_usd": self._said.tool_cost_usd}
        self._into("armor.assessment", given, path, entries, why)

    def _of_tool(self, tool: ToolDef, setting: str, entries: Mapping[str, str], why: str) -> None:
        given = {"not_applicable": tool.not_applicable, "errors": tool.errors}
        self._into("the armor.tool(...) of {}", given, (setting,), entries, why, tool.name)

    def _into(
        self, root: str, given: Any, path: Sequence[str], entries: Mapping[str, str], why: str, tool: str = ""
    ) -> None:  # fmt: skip
        there = ""
        while path and isinstance(given, Mapping) and given.get(path[0]):
            given, there, path = given[path[0]], there + (f'["{path[0]}"]' if there else path[0]), path[1:]
        inside = ", ".join(f"{_text(name)}: {value}" for name, value in entries.items())
        if path:
            for name in reversed(path[1:] if not there else path):
                inside = f"{_text(name)}: {{{inside}}}"
            if not there:
                inside = f"{path[0]}={{{inside}}}"
        self._add(f"In {f'{there} of ' if there else ''}{root}", f"{inside},", why, tool)

    # --- armor.assessment ------------------------------------------------------------------------------

    def _assessment(self) -> None:
        said, all_, records = self._said, list(self._containers), self._records()
        place = "In armor.assessment"
        if said.fresh is None:
            why = "this brings the test system back to its start, so that no run sees what another one wrote."
            if len(all_) == 1:
                self._add(place, f"fresh={all_[0]}.clear,", why)
            elif all_:
                self._add(place, f"fresh=lambda: [each.clear() for each in ({', '.join(all_)})],", why)
            else:
                self._add(place, "fresh=start_again,", f"{why} Write start_again: a function that does it.")
        blind = [c.subject or "" for c in self._status.values() if c.status is Status.NOT_ASSESSED and "`state`" in str(c.missing)]
        blind += [name for name, tool in self._tools.items() if tool.side_effect is SideEffectKind.UNKNOWN]
        if blind and said.state is None:
            why = (
                f"this returns everything that the test system holds, so that somebody sees whether a call of {_and(blind)} "
                "changes something that it should not."
            )
            if len(records) == 1:
                name = next(iter(records))
                self._add(place, f"state={name}.values," if isinstance(records[name], dict) else f"state=lambda: {name},", why)
            elif records:
                each = ", ".join(f'"{n}": {n}{".values()" if isinstance(r, dict) else ""}' for n, r in records.items())
                self._add(place, f"state=lambda: {{{each}}},", why)
            else:
                self._add(place, "state=all_records,", f"{why} Write all_records: a function that returns all records, as dicts.")
        if said.asked is None:
            self._asked(place)
        self._says()

    def _asked(self, place: str) -> None:
        writers = [tool for tool in self._tools.values() if tool.writes]
        if not writers:
            self._add(place, "asked=[],", "this says that nothing is to be written.")
            return
        called = {event.body.tool for event in self._events if isinstance(event.body, ToolCall)}
        tool = next((t for t in writers if t.name in called), writers[0])
        names = (*tool.identity_fields, *tool.content_fields) or tuple(_properties(tool))
        form = f'{{"tool": "{tool.name}", "fields": {{{", ".join(f"{_text(n)}: ..." for n in names)}}}}}'
        self._add(
            place, "asked=ASKED,",
            f"this is what the user asked for. Write ASKED from the task, and not from what the agent did: {form}.",
        )  # fmt: skip

    def _says(self) -> None:
        """The sentence comes from the review of a run, which reads it from the last message."""
        if CLAIMS not in self._open_points:
            return
        definitions, given = self._tools, self._said.says
        for events, report in self._runs:
            if report.run.final_message is None and report.run.requests:
                self._add(
                    "At the end of the function in armor.assessment", "return last_message",
                    "last_message is the text that your agent sends to the user. Nobody has seen one yet.",
                )  # fmt: skip
                return
            for todo in (todo for answer in report.answers if answer.check == CLAIMS for todo in answer.todo):
                found = re.search(r"says=(\{.*\})\)", todo)
                if found is None:
                    continue
                (tool, sentence), = json.loads(found[1]).items()
                fixed, why = todo.startswith("Let the agent"), "this is how your agent reports it. Its values are then compared with the records."
                if not _usable(definitions, tool, sentence):
                    names = definitions[tool].identity_fields
                    sentence, fixed = f"Done: {' '.join(f'{{{name}}}' for name in names)}.", True
                if fixed:
                    why = (
                        "nobody can compare the last message of your agent with the records. Let it end with this "
                        "sentence, with the values in place of the names."
                    )
                old = given.get(tool)
                if old is None:
                    self._setting(("says",), {tool: _text(sentence)}, why)
                    return
                sentences = [old, sentence] if isinstance(old, str) else [*old, sentence]
                if sentence not in sentences[:-1]:
                    line = f"{_text(tool)}: {json.dumps(sentences, ensure_ascii=False)},"
                    self._add(f"In says of armor.assessment, in place of the entry for {tool}", line, why)
                return

    def _cost(self) -> None:
        if COST not in self._open_points:
            return
        said, usage = self._said, [event.body for event in self._events if isinstance(event.body, ModelUsage)]
        if not usage:
            self._add(
                "In your agent, after each call of the model",
                'from plotarmor.runtime import current_run\ncurrent_run().usage("model", cost_usd=0.002)',
                "give the name of the model and what this call cost. It is 0 if there is no model.",
            )
        priced = said.prices.models if said.prices else {}
        for model in dict.fromkeys(one.model for one in usage if one.cost_microusd is None and one.model not in priced):
            self._add(f'In run.usage("{model}", ...) of your agent', "cost_usd=0.002,", "put what this call of the model cost.")
        prices = said.prices.tool_call_microusd if said.prices else {}
        given = said.tool_cost_usd
        if given is None and any(name not in prices for name in self._tools):
            self._add("In armor.assessment", "tool_cost_usd=0,", "put what one call of a tool costs in dollars.")
        elif isinstance(given, Mapping):
            unknown = {name: "0" for name in self._tools if name not in given and name not in prices}
            if unknown:
                self._setting(("tool_cost_usd",), unknown, "put what one call costs in dollars.")
        if said.max_cost_usd is None:
            self._add("In armor.assessment", "max_cost_usd=0.05,", "put your own limit in dollars for one success.")

    # --- One tool --------------------------------------------------------------------------------------

    def _tool(self, name: str, tool: ToolDef) -> None:
        open_ = {c for (c, of), found in self._status.items() if of == name and found.status is Status.NOT_ASSESSED}
        wrap = "In the armor.tool(...) of {}"
        answers, calls = list(self._answers(name)), list(self._calls(name))
        if not calls and "examples" not in self._said.tool_tests.get(name, {}) and open_:
            call = f"CALL_OF_{name.upper()}"
            self._setting(
                ("tool_tests", name), {"examples": f"[{call}]"},
                f"your agent did not call {name}, so nobody knows a call that works. Write {call}: its arguments, "
                f"such as {_form(tool)}.",
            )  # fmt: skip
        if tool.side_effect is SideEffectKind.UNKNOWN:
            seen = self._status.get(("side_effect", name))
            looked = self._said.state is not None and seen is not None and "not seen to write" in seen.summary
            only_reads = looked or (bool(self._containers) and not self._wrote.get(name, True))
            line, other = ("read", 'write "write" if it can write') if only_reads else ("write", 'write "read" if it only reads')
            self._add(wrap, f'side_effect="{line}",', f"this says what it does. Or {other}.", name)
        elif tool.writes:
            self._read_back(tool, open_, answers)
        if "timeout" in open_ and tool.timeout_ms is None and (not tool.writes or tool.identity_fields or tool.read_back):
            self._add(wrap, "timeout_ms=5_000,", "this is the longest time in milliseconds that one call can take.", name)
        if "output" in open_ and tool.output_schema is None and answers:
            line = f"output_schema={_literal(_schema(answers))},"
            self._add(wrap, line, "this says what it returns. It is read from real answers, so check it.", name)
        if "idempotency" in open_ and tool.writes and tool.idempotency is Idempotency.UNKNOWN:
            self._add(
                wrap, 'idempotency="none",',
                "this says that a second call writes again. If an argument marks a repeat, name that in its place: "
                'key_argument="...".', name,
            )  # fmt: skip
        self._errors(name, tool, open_)
        if (schema := self._status.get(("schema", name))) and schema.status is Status.NOT_MET and " accepted " in schema.summary:
            lines = [line for argument, rule in _properties(tool).items() for line in _refusal(argument, rule)]
            if lines:
                why = "a model can send anything, and this refuses a wrong argument before something happens."
                self._add("At the start of the function {}", "\n".join(lines), why, name)
        given = self._said.tool_tests.get(name, {})
        no = {c: _text(_REASONS[c]) for c in _REASONS if c in open_ and c not in given and c not in tool.not_applicable}
        if tool.pagination is not None:
            no.pop("pagination", None)
        if no:
            self._of_tool(
                tool, "not_applicable", no,
                "only what is true may stay here. For a tool that has one of these, docs/toolcert.md shows how to test it.",
            )  # fmt: skip

    def _read_back(self, tool: ToolDef, open_: set[str], answers: Sequence[Any]) -> None:
        """How to look up what a write really did. All of it stands together: one part needs the others."""
        if "read_back" not in open_ or (tool.read_back is not None and tool.effect_id_field is not None):
            return
        arguments, lines, why = list(_properties(tool)), [], "nobody could look up what it really did."
        identity = tool.identity_fields
        if not identity:
            identity = tuple([a for a in arguments if a.endswith("_id")][:1] or arguments[:1])
            if not identity:
                return
            lines.append(f"identity_fields={_literal(identity)},")
            why += " identity_fields are the arguments that say what is acted on, such as the customer or the order."
            if tool.timeout_ms is None:
                lines.append("timeout_ms=5_000,")
                why += " timeout_ms is the longest time that one call can still be writing."
        needed = (*identity, *tool.content_fields)
        found, field = None, tool.effect_id_field
        records = {name: list(r.values()) if isinstance(r, dict) else r for name, r in self._records().items()}
        for name, held in records.items():
            fields = [field] if field else _id_fields(answers, arguments)
            field = next((f for f in fields if all({f, *needed} <= record.keys() for record in held)), field)
            if field and all({field, *needed} <= record.keys() for record in held):
                found = f"{name}.values()" if isinstance(self._containers[name], dict) else name
                break
        field = field or next(iter(_id_fields(answers, arguments)), None)
        if tool.effect_id_field is None and field is not None:
            lines.append(f"effect_id_field={_text(field)},")
            why += " effect_id_field is the field of its answer that names the new record."
        if tool.read_back is None:
            if found:
                lines.append(f"read_back=lambda who: [each for each in {found} if who.items() <= each.items()],")
            else:
                write = f"records_of_{tool.name}"
                lines.append(f"read_back={write},")
                form = ", ".join(f"{_text(name)}: ..." for name in identity)
                why += f" Write {write}: a function that gets {{{form}}} and returns all records with that, as dicts."
        if lines:
            self._add("In the armor.tool(...) of {}", "\n".join(lines), why, tool.name)

    def _errors(self, name: str, tool: ToolDef, open_: set[str]) -> None:
        check = self._status.get(("errors", name))
        if check is not None and check.status is Status.NOT_MET:
            codes = re.findall(r"failed with (\S+), which the definition does not list", check.summary)
            if codes:
                self._of_tool(
                    tool, "errors", dict.fromkeys(codes, '"unknown"'),
                    'this lists the error. Write "no_effect" if it has surely changed nothing when it fails so. '
                    "ToolCert then tests that.",
                )  # fmt: skip
        tested = [event for events in self._tested if events[0].body.tools[0].name == name for event in events]  # type: ignore[union-attr]
        if "errors" not in open_ or not tool.writes or not tested:
            return
        seen = {e.body.error.code for e in tested if isinstance(e.body, ToolResult) and e.body.error is not None}
        seen |= self._said.tool_tests.get(name, {}).get("failures", {}).keys()  # there is a call for it already
        promised = [code for code, meaning in tool.errors.items() if meaning is ErrorMeaning.NO_EFFECT and code not in seen]
        for code in promised:
            call = f"CALL_WITH_{re.sub(r'[^A-Z0-9]+', '_', code.upper())}"
            self._setting(
                ("tool_tests", name, "failures"), {code: call},
                f"nothing shows yet that {code} of {name} really has no effect. Write {call}: the arguments of a call "
                f"that must fail with it, such as {_form(tool)}.",
            )  # fmt: skip

    # --- What the runs show ------------------------------------------------------------------------------

    def _records(self) -> dict[str, Any]:
        return {
            name: held for name, held in self._containers.items()
            if all(isinstance(each, Mapping) for each in (held.values() if isinstance(held, dict) else held))
        }  # fmt: skip

    def _calls(self, tool: str) -> Iterable[ToolCall]:
        return (e.body for e in self._events if isinstance(e.body, ToolCall) and e.body.tool == tool)

    def _answers(self, tool: str) -> Iterable[Any]:
        """What it returned when it worked. An answer that was too long or no JSON says nothing."""
        for events, _ in self._runs:
            mine = {e.body.call_id for e in events if isinstance(e.body, ToolCall) and e.body.tool == tool}
            for event in events:
                body = event.body
                if isinstance(body, ToolResult) and body.call_id in mine and body.status is ResultStatus.OK:
                    if body.result is not None and body.result.state is PayloadState.COMPLETE:
                        yield body.result.value


# --- Text ------------------------------------------------------------------------------------------------


def _usable(tools: Mapping[str, ToolDef], tool: str, sentence: str) -> bool:
    try:
        check_says(tools, {tool: sentence})
    except ValueError:
        return False
    return True


def _properties(tool: ToolDef) -> dict[str, Any]:
    found = tool.input_schema.get("properties", {})
    return {name: rule for name, rule in found.items() if isinstance(rule, dict)}


def _form(tool: ToolDef) -> str:
    return "{" + ", ".join(f"{_text(name)}: ..." for name in _properties(tool)) + "}"


def _id_fields(answers: Sequence[Any], arguments: Sequence[str]) -> list[str]:
    fields = [name for name in (answers[0] if answers and isinstance(answers[0], dict) else {}) if name not in arguments]
    return [name for name in fields if name == "id" or name.endswith("_id")]


def _schema(answers: Sequence[Any]) -> dict[str, Any]:
    """What all of these answers have in common."""
    kinds = {_KINDS[type(answer)] for answer in answers}
    if kinds == {"integer", "number"}:
        kinds = {"number"}
    if len(kinds) > 1:
        return {"type": sorted(kinds)} if len(kinds) == 2 and "null" in kinds else {}
    if kinds != {"object"}:
        return {"type": kinds.pop()}
    names = [name for name in answers[0] if all(name in answer for answer in answers)]
    fields = {name: {key: value for key, value in _schema([answer[name] for answer in answers]).items() if key == "type"} for name in names}
    return {"type": "object", "properties": fields, "required": names}


def _refusal(name: str, rule: Mapping[str, Any]) -> list[str]:
    """The lines that refuse what the input schema does not allow."""
    options = rule.get("anyOf", [rule])
    kinds = [kind for option in options for kind in ([option["type"]] if isinstance(option.get("type"), str) else option.get("type", [None]))]
    out = []
    if kinds and all(kind in _CLASSES for kind in kinds):
        classes = ", ".join(dict.fromkeys(_CLASSES[kind] for kind in kinds))
        classes = f"({classes})" if "," in classes else classes
        out += [f"if not isinstance({name}, {classes}):", f'    raise TypeError("{name} must be of type {" or ".join(kinds)}")']
    if isinstance(rule.get("enum"), list):
        out += [f"if {name} not in {rule['enum']!r}:", f'    raise ValueError("{name} has a value that is not allowed")']
    for setting, test, words in (
        ("minimum", f"{name} <", "is too small"), ("maximum", f"{name} >", "is too large"),
        ("minLength", f"len({name}) <", "is too short"), ("maxLength", f"len({name}) >", "is too long"),
        ("minItems", f"len({name}) <", "has too few items"),
    ):  # fmt: skip
        if setting in rule:
            out += [f"if {test} {rule[setting]}:", f'    raise ValueError("{name} {words}")']
    return out


def _literal(value: Any) -> str:
    """Python with the double quotes of the rest of the file."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_text(name)}: {_literal(item)}" for name, item in value.items()) + "}"
    if isinstance(value, tuple):
        return "(" + ", ".join(map(_literal, value)) + (",)" if len(value) == 1 else ")")
    if isinstance(value, list):
        return "[" + ", ".join(map(_literal, value)) + "]"
    return _text(value) if isinstance(value, str) else repr(value)


def _text(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _and(items: Iterable[str]) -> str:
    *some, last = dict.fromkeys(items) or [""]
    return f"{', '.join(some)} and {last}" if some else last
