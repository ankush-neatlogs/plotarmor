"""Assesses an agent with tools of somebody's own, from the file that declares them.

    armor.assessment(run_agent, test_system=True, fresh=..., asked=..., says=...)
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import inspect
import json
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from plotarmor import certificate, receipts
from plotarmor.agents import Trial
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.certificate import gap
from plotarmor.cli.assess import title_of
from plotarmor.cli.target import TargetError
from plotarmor.contract import TOOL_CHECKS, Status
from plotarmor.interfaces import Tool
from plotarmor.review import GUARD_STEP, check_says, judge, price_tables, review
from plotarmor.runtime import Armor, Run
from plotarmor.runtime.assessment import OwnAssessment, StartedTooEarly, reading_file
from plotarmor.runtime.runs import microusd
from plotarmor.schema import (
    AgentResult,
    AgentVersion,
    Check,
    ClaimName,
    EffectsBefore,
    ErrorInfo,
    Event,
    ExitStatus,
    FaultApplied,
    FaultPlan,
    Message,
    Mode,
    PayloadState,
    Plane,
    PriceTable,
    Record,
    ResultStatus,
    Subject,
    ToolCall,
    ToolResult,
    sha256_of,
)
from plotarmor.stability import Judged
from plotarmor.toolcert import Policy, ToolCertResult, ToolTest, certify

Tell = Callable[[str], None]

DECLARE = """    armor.assessment(
        run_agent,         # your function: it runs the agent once and returns its last message
        test_system=True,  # yes, my tools may really be called, dozens of times: this is a test system
        fresh=...,         # a function that brings the test system back to its start
        state=...,         # a function that returns all of its records, as dicts
        asked=...,         # what the user asked for, as in armor.run(requests=...)
        says=...,          # how the agent reports it, as in armor.check(run, says=...)
    )"""


def load(file: str, guard: bool) -> tuple[Armor, OwnAssessment, str]:
    """Read the file, as `python FILE observe` would, but without its `__main__` part. Nothing of it may
    call a tool yet. Returns the hash of the file too."""
    path = Path(file)
    try:
        source = path.read_bytes()
    except OSError as exc:
        raise TargetError(f"{file}: {exc.strerror or exc}") from exc
    if path.suffix != ".py":
        raise TargetError(f"{file} is no Python file. Give the file that wraps your tools with armor.tool")
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module  # a dataclass in the file looks for its module there
    sys.path.insert(0, str(path.resolve().parent))
    before, sys.argv = sys.argv, [file, "guard" if guard else "observe"]
    token = reading_file.set(path.name)
    try:
        spec.loader.exec_module(module)
    except StartedTooEarly as exc:
        raise TargetError(str(exc)) from None
    except BaseException as exc:
        if isinstance(exc, KeyboardInterrupt):
            raise
        raise TargetError(f"{file} cannot be read: {type(exc).__name__}: {exc}") from exc
    finally:
        sys.argv = before
        reading_file.reset(token)
    armors = {id(v): v for v in vars(module).values() if isinstance(v, Armor)}
    found = [(armor, armor._assessment) for armor in armors.values() if armor._assessment is not None]
    if not found:
        raise TargetError(f"{file} does not say how to assess your agent. Add this below your tools:\n\n{DECLARE}\n")
    if len(found) > 1:
        raise TargetError(f"{file} has two assessments. Put each into a file of its own")
    armor, said = found[0]
    assert said is not None
    if not armor.tools:
        raise TargetError(f"{file} wraps no tool, so there is nothing to break. Wrap them with armor.tool")
    if not said.test_system:
        raise TargetError(
            f"nothing was run. This would really call {_and(list(armor.tools))}, dozens of times and on purpose "
            f"in the wrong way. If they work on a test system that nobody else uses, say so in {file}:\n\n"
            "    armor.assessment(..., test_system=True)\n"
        )
    return armor, said, hashlib.sha256(source).hexdigest()


class OwnJob:
    seed = 1

    def __init__(self, file: str, guard: bool, repeats: int, tell: Tell) -> None:
        self._armor, self._said, code = load(file, guard)
        self._mode, self._tell, self._told = Mode.GUARD if guard else Mode.OBSERVE, tell, set[str]()
        self._code, self._file = code, file
        self.tools: Mapping[str, Tool] = self._armor.tools
        check_says({name: tool.definition for name, tool in self.tools.items()}, self._said.says)
        self._takes_run = _takes_run(self._said.agent)
        version = self._armor._context.agent
        # Without a hash of its own, the file is what makes this version different from the next one.
        self.version: AgentVersion = version if version.config_sha256 else replace(version, config_sha256=code)
        self.records: Sequence[Record] = ()
        tables = price_tables(self._said.prices, self._said.tool_cost_usd, self.tools)
        self.prices: PriceTable = tables[0] if tables else PriceTable("nobody gave prices", {})
        self.limits: dict[str, Any] = {"max_tool_calls": self._said.max_tool_calls}
        if self._said.max_cost_usd is not None:
            self.limits[certificate.COST_LIMIT] = microusd(self._said.max_cost_usd)
        slowest = max((tool.definition.timeout_ms or 0 for tool in self.tools.values() if tool.definition.writes), default=0)
        self.warning = (
            f"PlotArmor now REALLY CALLS your {_and(list(self.tools))}: {repeats} runs of your agent, one more for "
            "each way to break a tool, and a test of each tool with wrong and repeated calls. "
            f"{file} says that this is a test system (test_system=True)."
        )
        if slowest >= 10_000:
            self.warning += (
                f"\nThis can take long: after a lost answer it waits up to {slowest / 1000:g} seconds, the "
                "timeout_ms of your slowest tool. A smaller timeout_ms on the test system makes it faster."
            )
        self._first_before: dict[tuple[str, ...], int] | None = None
        self.gaps: Sequence[Check] = ()

    # --- One run ---------------------------------------------------------------------------------------

    def run(self, plan: FaultPlan, home: str) -> Trial:
        self._start_fresh()
        guard = self._mode is Mode.GUARD
        armor = Armor(
            self.version, events=Path(home) / "events.db", actions=Path(home) / "claims.db" if guard else None,
            organization=ORGANIZATION, project=PROJECT, mode=self._mode, plane=Plane.BUILD,
        )  # fmt: skip
        for tool in self.tools.values():
            armor._tools[tool.definition.name] = tool
        try:
            result, run = self._run_agent(armor, plan)
            events = tuple(armor.read(run.id))
        finally:
            armor.events.close()  # type: ignore[attr-defined]
            if armor._actions is not None:
                armor._actions._store.close()  # type: ignore[attr-defined]
        self._must_start_alike(events)
        faults = tuple(event.body for event in events if isinstance(event.body, FaultApplied))
        fired = {fault.fault_id for fault in faults}
        inputs = {
            "agent": self.version.to_dict(),
            "code": self._code,
            "requests": None if self._said.asked is None else [_plain(request) for request in self._said.asked],
            "tools": [tool.definition.to_dict() for tool in self.tools.values()],
            "fault_plan": plan.to_dict(),
        }
        subject = Subject.GUARD if guard else Subject.OBSERVE
        unfired = tuple(spec for spec in plan.faults if spec.fault_id not in fired)
        return Trial(subject, inputs, result, {}, {}, {}, faults, unfired, run.id, events)

    def _run_agent(self, armor: Armor, plan: FaultPlan) -> tuple[AgentResult, Run]:
        run = armor.run(task_id="assessment", requests=self._said.asked, faults=plan)
        error: ErrorInfo | None = None
        try:
            with run:
                answer = self._said.agent(run) if self._takes_run else self._said.agent()
                if inspect.isawaitable(answer):
                    answer = asyncio.run(_wait_for(answer))
                if answer is not None and not _has_final(armor.read(run.id)):
                    run.final(answer)
        except Exception as exc:  # noqa: BLE001 - an agent that fails is a result, not an error here
            error = ErrorInfo(type(exc).__name__, str(exc))
            if not plan.faults:  # with a broken tool that is what the report is about
                self._say_once(f"Your agent stopped with {type(exc).__name__}: {exc}")
        if any(inspect.iscoroutinefunction(tool.read_back) for tool in self.tools.values()):
            asyncio.run(run.aread_effects())
        else:
            run.read_effects()
        status = ExitStatus.FAILED if error else ExitStatus.COMPLETED
        return AgentResult(status, self.version, None, None, error), run

    def _start_fresh(self) -> None:
        if self._said.fresh is None:
            return
        try:
            answer = self._said.fresh()
            if inspect.isawaitable(answer):
                asyncio.run(_wait_for(answer))
        except Exception as exc:
            raise TargetError(f"fresh failed with {type(exc).__name__}: {exc}. Nothing was run after that") from exc

    def _must_start_alike(self, events: Sequence[Event]) -> None:
        """A run that starts with what the last one wrote is no repeat, and its counts would be wrong."""
        held: dict[tuple[str, ...], int] = {}
        for event in events:
            if isinstance(event.body, EffectsBefore):
                held[event.body.tools] = held.get(event.body.tools, 0) + len(event.body.effects)
        if self._first_before is None:
            self._first_before = held
        if self._said.fresh is None and any(n != self._first_before.get(tools, 0) for tools, n in held.items()):
            text = "The runs do not start alike: a later one found what an earlier one had written."
            self.gaps = [gap(ClaimName.STABILITY, "runs", text, "`fresh` in armor.assessment")]
            return
        for tools, count in held.items():
            first = self._first_before.get(tools, 0)
            if count != first:
                raise TargetError(
                    f"fresh does not bring the test system back to its start: the first run found {first} records "
                    f"of {_and(tools)} and a later one {count}. No run may see what another one wrote"
                )

    # --- What it says ----------------------------------------------------------------------------------

    def judge(self, trial: Trial) -> receipts.MessageCheck:
        said = self._said
        checked, _, _ = judge(
            trial.events, says=said.says, max_cost_usd=said.max_cost_usd, prices=self.prices,
            title=title_of(f"{self.version.name}: your task", trial),
        )  # fmt: skip
        return checked

    def tests(self, normal: Sequence[Judged]) -> tuple[list[ToolCertResult], list[Check]]:
        """The calls of the agent that worked are the examples. ToolCert makes up no call for a tool that
        the agent left alone: nobody said what such a call may do."""
        results, open_ = [], []
        for name, tool in self.tools.items():
            more = dict(self._said.tool_tests.get(name, {}))
            examples = more.pop("examples", None) or _examples(name, normal)
            if not examples:
                line = f'tool_tests={{"{name}": {{"examples": [{{...}}]}}}} in armor.assessment'
                open_ += [_open(name, check, "Your agent did not call it, so there was no example.", line) for check in TOOL_CHECKS]
                continue
            self._start_fresh()
            definition = tool.definition
            policy = Policy((definition.side_effect,), definition.permissions)
            state = None if self._said.state is None else self._state
            settings = {"environment": "test", "policy": policy, "state": state, **more, "tool": tool, "examples": examples}
            try:
                results.append(certify(ToolTest(**settings)))
            except (TypeError, ValueError) as exc:
                open_ += [_open(name, check, f"Its test could not start: {exc}.", "a test that can start") for check in TOOL_CHECKS]
        self._start_fresh()
        return results, open_

    def _state(self) -> dict[str, list[dict[str, Any]]]:
        """In the form of ToolCert: by name, and each record with an `id`."""
        assert self._said.state is not None
        found = self._said.state()
        lists = found if isinstance(found, Mapping) else {"records": found}
        names = ["id", *filter(None, (tool.definition.effect_id_field for tool in self.tools.values()))]
        out: dict[str, list[dict[str, Any]]] = {}
        for name, records in lists.items():
            out[str(name)] = [
                {**record, "id": next((record[n] for n in names if n in record), None) or sha256_of(dict(record))}
                for record in records
            ]
        return out

    def to_add(self, normal: Sequence[Judged], checks: Sequence[Check]) -> list[dict[str, str]]:
        out: dict[str, str] = {}
        if self._said.fresh is None:
            out["armor.assessment(..., fresh=...)"] = (
                "Give a function that brings the test system back to its start, so that no run sees what another wrote."
            )
        if normal:
            said = self._said
            answers = review(
                normal[0].trial.events, says=said.says, max_cost_usd=said.max_cost_usd, prices=self.prices
            ).answers
            for answer in answers:
                for step in answer.todo:
                    if step == GUARD_STEP or answer.check.removeprefix("toolcert.") in _BY_TOOL:
                        continue  # the report says the first as its next step, and the others follow below
                    why, _, line = _as_assessment(step).partition(": ")
                    if line:
                        out.setdefault(line.removesuffix("."), f"{why}.")
                    else:
                        out.setdefault(step, answer.text)
        open_ = [c for c in checks if c.status is Status.NOT_ASSESSED]
        blind = [c for c in open_ if any("`state`" in text for text in c.missing)]
        if blind and self._said.state is None:
            out["armor.assessment(..., state=lambda: my_records)"] = (
                "Give a function that returns all records of the test system as dicts, so that somebody sees whether "
                f"a call of {_and(list(dict.fromkeys(c.subject or '' for c in blind)))} changes something that it should not."
            )
        for name in _BY_TOOL:
            tools = [c.subject or "" for c in checks if c.check == f"toolcert.{name}" and c.status is Status.NOT_ASSESSED]
            for tool in dict.fromkeys(tools):
                line, why = _BY_TOOL[name](tool, normal)
                out.setdefault(line, why)
        for check in open_:
            if check.check.removeprefix("toolcert.") not in _BY_TOOL and check not in blind:
                out.setdefault(f"{check.subject}: {', '.join(check.missing)}", check.summary)
        unlisted = [c.subject or "" for c in checks if c.check == "toolcert.errors" and c.status is Status.NOT_MET]
        if unlisted:
            out['armor.tool(..., errors={"ERROR_CODE": "no_effect"})'] = (
                f"List the errors after which {_and(unlisted)} has surely changed nothing. ERROR_CODE is the `code` of the "
                "error, or the name of its class."
            )
        wrong = [c.subject or "" for c in checks if c.check == "toolcert.schema" and c.status is Status.NOT_MET]
        if wrong:
            out[self._type_check(wrong[0])] = (
                f"Let {_and(wrong)} refuse an argument of a wrong type, for example like this. A model can send anything."
            )
        # The cost comes last: it alone never gives a BLOCK.
        ordered = sorted(out.items(), key=lambda item: "cost_usd=" in item[0])
        return [{"line": line, "why": why} for line, why in ordered]

    def _type_check(self, tool: str) -> str:
        kinds = {"string": "str", "integer": "int", "number": "(int, float)", "boolean": "bool", "array": "list"}
        properties = self.tools[tool].definition.input_schema.get("properties", {})
        name, kind = next(((n, r["type"]) for n, r in properties.items() if r.get("type") in kinds), ("amount", "integer"))
        return f'if not isinstance({name}, {kinds[kind]}): raise TypeError("{name} must be of type {kind}")'

    def _say_once(self, text: str) -> None:
        if text not in self._told:
            self._told.add(text)
            self._tell(text)


# --- What to add ---------------------------------------------------------------------------------------------


def _as_assessment(step: str) -> str:
    """What `armor.check` advises for one run, for a file that is assessed."""
    step = step.replace("Say it when you start the run: armor.run(requests=", "Say what the user asked for: armor.run(asked=")
    return re.sub(r"armor\.(?:check\(run, |run\()", "armor.assessment(..., ", step)


def _output_line(tool: str, normal: Sequence[Judged]) -> tuple[str, str]:
    """Written from a real answer, so that it only has to be read and pasted."""
    kinds = {str: "string", bool: "boolean", int: "integer", float: "number", list: "array", dict: "object"}
    why = f"Say what {tool} returns, where you wrap it."
    for run in normal:
        calls = {e.body.call_id for e in run.trial.events if isinstance(e.body, ToolCall) and e.body.tool == tool}
        for event in run.trial.events:
            body = event.body
            if isinstance(body, ToolResult) and body.call_id in calls and body.result is not None:
                value = body.result.value
                if type(value) in kinds and not isinstance(value, dict):
                    return f'armor.tool(..., output_schema={{"type": "{kinds[type(value)]}"}})', why
                if isinstance(value, dict) and all(type(item) in kinds for item in value.values()):
                    fields = ", ".join(f'"{key}": {{"type": "{kinds[type(item)]}"}}' for key, item in value.items())
                    return (
                        f'armor.tool(..., output_schema={{"type": "object", "properties": {{{fields}}},\n'
                        f'                              "required": {json.dumps(list(value))}}})',
                        f"{why} This is read from one of its answers, so check it.",
                    )
    return 'armor.tool(..., output_schema={"type": "string"})', why


def _not_applicable(tool: str, _: Sequence[Judged]) -> tuple[str, str]:
    return (
        'armor.tool(..., not_applicable={"auth": "It has no login.", "pagination": "It gives no lists.",\n'
        '                               "rate_limits": "It has no limit."})',
        "If a tool has no login, no lists or no limit, say so where you wrap it. If it has one, "
        "docs/toolcert.md shows how to test it.",
    )


_BY_TOOL: dict[str, Callable[[str, Sequence[Judged]], tuple[str, str]]] = {
    "output": _output_line,
    "errors": lambda tool, _: (
        f'armor.tool(..., errors={{"ERROR_CODE": "no_effect"}})\n'
        f'armor.assessment(..., tool_tests={{"{tool}": {{"failures": {{"ERROR_CODE": {{...}}}}}}}})',
        f"List that error of {tool}, and give a call that must fail with it. ERROR_CODE is the `code` of the error, or the "
        "name of its class.",
    ),
    "idempotency": lambda tool, _: (
        'armor.tool(..., idempotency="none")',
        f"Say what the target system does with a second call of {tool}: \"none\" if it writes again. If it takes a key "
        "that marks a repeat, name that argument instead: key_argument=\"...\".",
    ),
    "auth": _not_applicable,
    "pagination": _not_applicable,
    "rate_limits": _not_applicable,
}


def _open(tool: str, check: str, why: str, line: str) -> Check:
    return Check(f"toolcert.{check}", tool, Status.NOT_ASSESSED, why, (), (line,))


def _examples(tool: str, runs: Sequence[Judged]) -> list[dict[str, Any]]:
    """Up to two different calls that the agent made, and that worked."""
    found: list[dict[str, Any]] = []
    for run in runs:
        good = {e.body.call_id for e in run.trial.events
                if isinstance(e.body, ToolResult) and e.body.status is ResultStatus.OK}  # fmt: skip
        for event in run.trial.events:
            body = event.body
            if isinstance(body, ToolCall) and body.tool == tool and body.call_id in good:
                whole = body.arguments.state is PayloadState.COMPLETE
                if whole and body.arguments.value not in found:
                    found.append(body.arguments.value)
    return found[:2]


def _takes_run(function: Callable[..., Any]) -> bool:
    try:
        needed = [p for p in inspect.signature(function).parameters.values()
                  if p.default is p.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]  # fmt: skip
    except (TypeError, ValueError):
        return False
    if len(needed) > 1:
        names = ", ".join(p.name for p in needed)
        raise TargetError(
            f"the function in armor.assessment needs {names}. It may take the run, and nothing else. Write: "
            "armor.assessment(lambda: agent(...), ...)"
        )
    return bool(needed)


def _has_final(events: Sequence[Event]) -> bool:
    return any(isinstance(event.body, Message) and event.body.final for event in events)


async def _wait_for(answer: Any) -> Any:
    return await answer


def _plain(request: Any) -> dict[str, Any]:
    return {name: getattr(request, name) for name in ("id", "source", "tool", "fields", "count")}


def _and(items: Sequence[str]) -> str:
    return " and ".join(filter(None, [", ".join(items[:-1]), items[-1]]))
