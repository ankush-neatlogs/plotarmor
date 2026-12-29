"""What the owner of an agent can write into their file to close what `plotarmor assess FILE` left open.

Each line can be pasted as it is, at the place that its explanation names first. What only the owner can
know has a name there, such as `asked=ASKED`, and the explanation says what to write under it. A point
that no line can close is not here: the report says what is missing.
"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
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
from plotarmor.toolcert import OpenPoint, open_points

_KINDS = {str: "string", bool: "boolean", int: "integer", float: "number", list: "array", dict: "object", type(None): "null"}
_CLASSES = {"string": "str", "boolean": "bool", "integer": "int", "number": "int, float", "array": "list", "object": "dict",
            "null": "type(None)"}  # fmt: skip
_TRY_AGAIN = """\
import functools, time
def try_again(call, *needs):
    @functools.wraps(call)
    def again(*args, **kwargs):
        for _ in range(3):
            try:
                answer = call(*args, **kwargs)
                if not needs or isinstance(answer, dict) and all(name in answer for name in needs):
                    return answer
                problem = ValueError("the answer is not complete")
            except Exception as error:
                problem = error
                time.sleep(getattr(error, "retry_after_ms", 0) / 1000)
        raise problem
    return again"""
_REASONS = {"auth": "It has no login.", "pagination": "It gives no lists.", "rate_limits": "It has no limit."}
_UNKNOWN_POINT_IDS = {"not_examined"}
_KNOWN_POINT_IDS = {
    "needs_all_items", "needs_answer", "needs_auth", "needs_effect", "needs_effect_count", "needs_example",
    "needs_failure_example", "needs_hook", "needs_identity_fields", "needs_input_check", "needs_input_schema",
    "needs_output_answer", "needs_output_schema", "needs_page_storage", "needs_pagination", "needs_pagination_example",
    "needs_permission_policy", "needs_rate_limit", "needs_read_back", "needs_second_example", "needs_side_effect",
    "needs_state", "needs_timeout", "needs_timeout_hook", "needs_error_declaration",
}


@dataclass(frozen=True, slots=True)
class _Entry:
    code: str
    why: str


class Advice:
    """`containers` are the lists and dicts of the file that were empty at its start and that a run
    filled. In a small file they are the test system, and so the line can name them. `wrote` says which
    tool changed one of them in its test, and `gave_up` after which failed lookup the agent stopped."""

    def __init__(
        self, tools: Mapping[str, Tool], said: OwnAssessment, runs: Sequence[tuple[Sequence[Event], Report]],
        checks: Sequence[Check], tested: Sequence[Sequence[Event]], containers: Mapping[str, Any],
        wrote: Mapping[str, bool], gave_up: Sequence[str],
    ) -> None:  # fmt: skip
        self._tools = {name: tool.definition for name, tool in tools.items()}
        self._functions = {name: tool.function for name, tool in tools.items()}
        self._said, self._runs, self._tested = said, runs, tested
        self._events = [event for events, _ in runs for event in events]
        self._status = {(c.check.removeprefix("toolcert."), c.subject): c for c in checks if c.check.startswith("toolcert.")}
        self._open_points = {a.check for _, report in runs for a in report.answers if a.status is Status.NOT_ASSESSED}
        self._points = tuple(point for events in tested for point in open_points(events))
        self._containers, self._wrote, self._gave_up = containers, wrote, gave_up
        # The place and the line, the tools that it is for, and why.
        self._found: dict[tuple[str, str], tuple[list[str], str]] = {}
        self._entries: dict[str, Any] = {}

    def items(self) -> list[dict[str, str]]:
        self._assessment()
        for name, tool in self._tools.items():
            self._tool(name, tool)
        said = self._said
        self._try_again()
        self._entries_of("armor.assessment", {"says": said.says, "tool_tests": said.tool_tests}, self._entries)
        self._cost()  # last: it alone never gives a BLOCK
        items = [
            {"line": line, "why": f"{place.replace('{}', _and(tools))}: {why}"}
            for (place, line), (tools, why) in self._found.items()
        ]
        seen_fallbacks: set[tuple[str, str]] = set()
        for point in self._points:
            if point.id not in _UNKNOWN_POINT_IDS and point.id in _KNOWN_POINT_IDS:
                continue
            check = self._status.get((point.check, point.tool))
            sentence = check.summary if check is not None else f"ToolCert left {point.check} open."
            key = (point.tool, sentence)
            if key not in seen_fallbacks:
                items.append({"line": "", "why": f"{point.tool}: {sentence}"})
                seen_fallbacks.add(key)
        return items

    # --- Where ---------------------------------------------------------------------------------------

    def _add(self, place: str, line: str, why: str, tool: str = "") -> None:
        """`{}` in the place stands for the tools: the same line for several is there once."""
        tools = self._found.setdefault((place, line), ([], why))[0]
        if tool and tool not in tools:
            tools.append(tool)

    def _has_point(self, tool: str, check: str, point_id: str) -> bool:
        return any(point.tool == tool and point.check == check and point.id == point_id for point in self._points)

    def _points_for(self, tool: str, check: str, point_id: str) -> tuple[OpenPoint, ...]:
        return tuple(point for point in self._points if point.tool == tool and point.check == check and point.id == point_id)

    def _put(self, *path: str, code: str, why: str) -> None:
        """An entry for a dict in armor.assessment. They are kept until the end, because a setting can only
        be given once: what two tools need goes into one line."""
        tree = self._entries
        for name in path[:-1]:
            tree = tree.setdefault(name, {})
        tree[path[-1]] = _Entry(code, why)

    def _entries_of(self, root: str, given: Mapping[str, Any], tree: Mapping[str, Any], tool: str = "", inside: str = "") -> None:
        """The part that is new goes in one line, and what the file already has is only named."""
        new = {}
        for name, item in tree.items():
            if isinstance(item, dict) and isinstance(given.get(name), Mapping) and given[name]:
                self._entries_of(root, given[name], item, tool, f"{inside}[{_text(name)}]" if inside else name)
            else:
                new[name] = item
        for name, item in new.items() if not inside else [("", new)] if new else []:
            code = _code(item)
            line = f"{name}={code}," if name else f"{code[1:-1]},"
            self._add(f"In {inside + ' of ' if inside else ''}{root}", line, " ".join(dict.fromkeys(_whys(item))), tool)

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
        blind = [
            c.subject or ""
            for c in self._status.values()
            if c.status is Status.NOT_ASSESSED and self._has_point(c.subject or "", c.check.removeprefix("toolcert."), "needs_state")
        ]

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
                    self._put("says", tool, code=_text(sentence), why=why)
                    return
                sentences = [old, sentence] if isinstance(old, str) else [*old, sentence]
                if sentence not in sentences[:-1]:
                    line = f"{_text(tool)}: {json.dumps(sentences, ensure_ascii=False)},"
                    self._add(f"In says of armor.assessment, in place of the entry for {tool}", line, why)
                return

    def _cost(self) -> None:
        # A build still needs a limit even when the single-run cost check does not apply.
        if self._said.max_cost_usd is not None and COST not in self._open_points:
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
            unknown = {n: _Entry("0", "put what one call costs in dollars.") for n in self._tools if n not in {**given, **prices}}
            self._entries_of("armor.assessment", {"tool_cost_usd": given}, {"tool_cost_usd": unknown})
        if said.max_cost_usd is None:
            self._add("In armor.assessment", "max_cost_usd=0.05,", "put your own limit in dollars for one success.")

    # --- One tool --------------------------------------------------------------------------------------

    def _tool(self, name: str, tool: ToolDef) -> None:
        open_ = {c for (c, of), found in self._status.items() if of == name and found.status is Status.NOT_ASSESSED}
        wrap = "In the armor.tool(...) of {}"
        answers, calls = list(self._answers(name)), list(self._calls(name))
        if not calls and "examples" not in self._said.tool_tests.get(name, {}) and open_:
            call = _constant(f"CALL_OF_{name}")
            why = f"your agent did not call {name}, so nobody knows a call that works. Write {call}: its arguments, such as {_form(tool)}."
            self._put("tool_tests", name, "examples", code=f"[{call}]", why=why)
        if tool.side_effect is SideEffectKind.UNKNOWN:
            points = self._points_for(name, "side_effect", "needs_side_effect")
            only_reads = bool(points and points[0].code == "read") or (
                bool(self._containers) and not self._wrote.get(name, True)
            )
            line, other = ("read", 'write "write" if it can write') if only_reads else ("write", 'write "read" if it only reads')
            self._add(wrap, f'side_effect="{line}",', f"this says what it does. Or {other}.", name)
        elif tool.writes:
            self._read_back(tool, open_, answers)
        if tool.status is None and CLAIMS in self._open_points:
            self._record_status_advice(name, tool, answers, wrap)
        if "timeout" in open_ and tool.timeout_ms is None and (not tool.writes or tool.identity_fields or tool.read_back):
            self._add(wrap, "timeout_ms=5_000,", "this is the longest time in milliseconds that one call can take.", name)
        for point in self._points_for(name, "output", "needs_output_schema"):
            if point.code and "..." not in point.code:
                line = f"output_schema={point.code},"
                self._add(wrap, line, "this says what it returns. It is read from real answers, so check it.", name)
        if tool.writes and tool.idempotency is Idempotency.UNKNOWN and ("idempotency" in open_ or not tool.key_argument):
            self._add(
                wrap, 'idempotency="none",',
                "this says that a second call writes again. If an argument marks a repeat, name that in its place: "
                'key_argument="...".', name,
            )  # fmt: skip
        self._errors(name, tool, open_)
        if calls and "examples" not in self._said.tool_tests.get(name, {}) and self._has_point(name, "idempotency", "needs_second_example"):
            call = _constant(f"OTHER_CALL_OF_{name}")
            why = f"the test of {name} needs another example. Write {call}: its arguments, such as {_form(tool)}."
            self._put("tool_tests", name, "examples", code=f"[{_literal(calls[0].arguments.value)}, {call}]", why=why)
        if (schema := self._status.get(("schema", name))) and schema.status in (Status.NOT_MET, Status.NOT_ASSESSED) and self._has_point(name, "schema", "needs_input_check"):
            lines = [line for argument, rule in _properties(tool).items() for line in _refusal(argument, rule)]
            if lines:
                why = "a model can send anything, and this refuses a wrong argument before something happens."
                self._add("At the start of the function {}", "\n".join(lines), why, name)
        given = self._said.tool_tests.get(name, {})
        why = "only what is true may stay here. For a tool that has one of these, docs/toolcert.md shows how to test it."
        no = {c: _Entry(_text(_REASONS[c]), why) for c in _REASONS if c in open_ and c not in given and c not in tool.not_applicable}
        if tool.pagination is not None:
            no.pop("pagination", None)
        if no:
            self._entries_of("the armor.tool(...) of {}", {"not_applicable": tool.not_applicable}, {"not_applicable": no}, name)

    def _record_status_advice(self, name: str, tool: ToolDef, answers: Sequence[Any], wrap: str) -> None:
        values: dict[str, list[str]] = {}
        for answer in answers:
            if not isinstance(answer, Mapping):
                continue
            for field in ("status", "state"):
                value = answer.get(field)
                if isinstance(value, str):
                    values.setdefault(field, []).append(value)
        for field, found in values.items():
            ordered = tuple(dict.fromkeys(found))
            failed = tuple(value for value in ordered if "failed" in value.casefold().replace("_", " ").split())
            if not failed:
                continue
            done = tuple(value for value in ordered if value not in failed)
            line = f"status=RecordStatus({_text(field)}, done={_literal(done)}, failed={_literal(failed)}),"
            why = "the records have status values, but the tool does not declare which values mean done or failed. Confirm these values."
            self._add("At the top of your file", "from plotarmor.schema import RecordStatus", why, name)
            self._add(wrap, line, why, name)
            return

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
                write = f"records_of_{re.sub(r'[^0-9a-zA-Z]+', '_', tool.name)}"
                lines.append(f"read_back={write},")
                form = ", ".join(f"{_text(name)}: ..." for name in identity)
                why += f" Write {write}: a function that gets {{{form}}} and returns all records with that, as dicts."
        if lines:
            self._add("In the armor.tool(...) of {}", "\n".join(lines), why, tool.name)

    def _errors(self, name: str, tool: ToolDef, open_: set[str]) -> None:
        codes = [point.code for point in self._points_for(name, "errors", "needs_error_declaration") if point.code]
        if codes:
            why = 'this lists the error. Write "no_effect" if it has surely changed nothing when it fails so. ToolCert then tests that.'
            new = dict.fromkeys(codes, _Entry('"unknown"', why))
            self._entries_of("the armor.tool(...) of {}", {"errors": tool.errors}, {"errors": new}, name)
        tested = [event for events in self._tested if events[0].body.tools[0].name == name for event in events]  # type: ignore[union-attr]
        if "errors" not in open_ or not tool.writes or not tested:
            return
        seen = {e.body.error.code for e in tested if isinstance(e.body, ToolResult) and e.body.error is not None}
        seen |= self._said.tool_tests.get(name, {}).get("failures", {}).keys()  # there is a call for it already
        promised = [code for code, meaning in tool.errors.items() if meaning is ErrorMeaning.NO_EFFECT and code not in seen]
        for code in promised:
            call = _constant(f"{name}_WITH_{code}")
            why = (
                f"nothing shows yet that {code} of {name} really has no effect. Write {call}: the arguments of a call "
                f"that must fail with it, such as {_form(tool)}."
            )
            self._put("tool_tests", name, "failures", code, code=call, why=why)

    def _try_again(self) -> None:
        """The agent did no harm, and it did not do its task either. A lookup can be made again safely."""
        if not self._gave_up:
            return
        lines, tools = [], [self._tools[name] for name in self._gave_up if name.isidentifier()]
        for tool in tools:
            answers = list(self._answers(tool.name))
            needs = (tool.output_schema or (_schema(answers) if answers else {})).get("required", [])
            lines.append(f"{tool.name} = try_again({', '.join([tool.name, *map(_text, needs)])})")
        waits = inspect.iscoroutinefunction
        code = _TRY_AGAIN
        if tools and all(waits(self._functions[tool.name]) for tool in tools):
            code = code.replace("    def again", "    async def again").replace("= call(", "= await call(")
            code = code.replace("import functools, time", "import asyncio, functools").replace("time.sleep", "await asyncio.sleep")
        elif not tools or any(waits(self._functions[tool.name]) for tool in tools):
            return
        names = _and([tool.name for tool in tools])
        self._add(
            "Above armor.assessment", "\n".join([code, *lines]),
            f"your agent gives up when {names} fails once. It writes nothing then, and it does not do its task either, "
            "and a PASS needs that. A lookup can be made again safely, and this does it for an agent that calls "
            f"{names} by its name.",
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


def _code(item: Any) -> str:
    return item.code if isinstance(item, _Entry) else "{" + ", ".join(f"{_text(name)}: {_code(each)}" for name, each in item.items()) + "}"


def _whys(item: Any) -> Iterator[str]:
    if isinstance(item, _Entry):
        yield item.why
    else:
        for each in item.values():
            yield from _whys(each)


def _constant(name: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", name.upper())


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
