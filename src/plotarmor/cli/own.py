"""Assesses an agent with tools of somebody's own, from the file that declares them.

    armor.assessment(run_agent, test_system=True, fresh=..., asked=..., says=...)
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.util
import inspect
import sys
import traceback
from collections.abc import Callable, Mapping, Sequence
from contextlib import redirect_stdout
from copy import copy
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType
from typing import Any

from plotarmor import certificate, chaosbench, receipts
from plotarmor.agents import Trial
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.certificate import gap
from plotarmor.cli.advice import Advice
from plotarmor.cli.assess import title_of
from plotarmor.cli.target import TargetError
from plotarmor.contract import TOOL_CHECKS, Status
from plotarmor.interfaces import Tool
from plotarmor.review import check_says, judge, price_tables, review
from plotarmor.runtime import Armor, Run
from plotarmor.runtime.assessment import Consent, OwnAssessment, reading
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
    Request,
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


@dataclass(frozen=True, slots=True)
class OwnFile:
    armor: Armor
    said: OwnAssessment
    sha256: str
    module: ModuleType
    mode: Mode
    mode_source: str


@dataclass(frozen=True, slots=True)
class _Read:
    path: Path
    source: bytes
    module: ModuleType
    consent: Consent
    failed: BaseException | None


def load(file: str, mode: Mode | str | bool | None = None) -> OwnFile:
    """Read an agent file and resolve its mode from a flag or from its Armor declaration."""
    path = Path(file)
    try:
        source = path.read_bytes()
    except OSError as exc:
        raise TargetError(f"{file}: {exc.strerror or exc}") from exc
    if path.suffix != ".py":
        raise TargetError(f"{file} is no Python file. Give the file that wraps your tools with armor.tool")
    forced = _mode(mode)
    read = _read(path, source, forced)
    source_name = _mode_source(forced)
    if forced is None and isinstance(read.failed, IndexError):
        read.consent.given = True
        read = _read(path, source, Mode.OBSERVE)
        source_name = "set in file"
    said = _said(file, read.path, read.source, read.module, read.consent, read.failed)
    read.consent.given = True
    armor, assessment = said
    effective = forced or Mode(armor._context.mode)
    return OwnFile(armor, assessment, hashlib.sha256(source).hexdigest(), read.module, effective, source_name)


def _read(path: Path, source: bytes, forced: Mode | None) -> _Read:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module  # a dataclass in the file looks for its module there
    sys.path.insert(0, str(path.resolve().parent))
    before, sys.argv = sys.argv, [str(path)] if forced is None else [str(path), forced.value]
    failed: BaseException | None = None
    with reading(path.name) as consent:
        try:
            spec.loader.exec_module(module)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001 - also a file that calls sys.exit()
            failed = exc
        finally:
            sys.argv = before
    return _Read(path, source, module, consent, failed)


def _mode(mode: Mode | str | bool | None) -> Mode | None:
    if mode is None:
        return None
    if isinstance(mode, bool):
        return Mode.GUARD if mode else Mode.OBSERVE
    return Mode(mode)


def _mode_source(mode: Mode | None) -> str:
    return f"--{mode.value}" if mode is not None else "set in file"


def _said(
    file: str, path: Path, source: bytes, module: ModuleType, consent: Consent, failed: BaseException | None
) -> tuple[Armor, OwnAssessment]:
    if consent.tried:
        # From whatever thread, and also if the file caught the exception.
        raise TargetError(
            f"{file} calls {_and(list(dict.fromkeys(consent.tried)))} while it is being read, before anything was "
            "allowed. PlotArmor stopped that, and none of your wrapped tools has run. Put the lines that start "
            'your agent at the end of the file, under:  if __name__ == "__main__":'
        )
    if isinstance(failed, ImportError) and "relative import" in str(failed) and _level(source):
        raise TargetError(_relative(file, path, source)) from failed
    if failed is not None:
        raise TargetError(f"{file} cannot be read{_line(path, failed)}: {type(failed).__name__}: {failed}") from failed
    armors = {id(v): v for v in vars(module).values() if isinstance(v, Armor)}
    found = [(armor, armor._assessment) for armor in armors.values() if armor._assessment is not None]
    if not found:
        raise TargetError(f"{file} does not say how to assess your agent. Add this below your tools:\n\n{DECLARE}\n")
    if len(found) > 1:
        raise TargetError(f"{file} has two assessments. Put each into a file of its own")
    armor, said = found[0]
    if not armor.tools:
        raise TargetError(f"{file} wraps no tool, so there is nothing to break. Wrap them with armor.tool")
    if not said.test_system:
        raise TargetError(
            f"none of your wrapped tools has run. This would really call {_and(list(armor.tools))}, dozens of times "
            f"and on purpose in the wrong way. If they work on a test system that nobody else uses, say so in {file}:"
            "\n\n    armor.assessment(..., test_system=True)\n"
        )
    _check_asked(file, armor.tools, said.asked or ())
    return armor, said


def _check_asked(file: str, tools: Mapping[str, Tool], asked: Sequence[Request]) -> None:
    """A slip in a name would look as if the agent had not done what it was asked for."""
    for request in asked:
        tool = tools.get(request.tool)
        if tool is None:
            raise TargetError(f"{file}: asked names the tool {request.tool!r}. The tools are {_and(list(tools))}")
        arguments = tool.definition.input_schema.get("properties", {})
        wrong = [name for name in request.fields if name not in arguments]
        if wrong and not tool.definition.input_schema.get("additionalProperties", True):
            raise TargetError(
                f"{file}: asked names {_and(wrong)}, which {request.tool} does not take. It takes {_and(list(arguments))}"
            )


def _line(path: Path, failed: BaseException) -> str:
    """The last line of the file itself that was at work."""
    frames = traceback.extract_tb(failed.__traceback__)
    lines = [frame.lineno for frame in frames if Path(frame.filename).resolve() == path.resolve()]
    return f", line {lines[-1]}" if lines else ""


def _level(source: bytes) -> int:
    """How far up the relative imports of the file go. 0: it has none."""
    return max((node.level for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ImportFrom)), default=0)


def _relative(file: str, path: Path, source: bytes) -> str:
    """The file is a part of a package, and read alone it has none. A second file can import it."""
    folder, names = path.resolve().parent, [path.stem]
    while len(names) <= _level(source) or (folder / "__init__.py").exists():
        names.insert(0, folder.name)
        folder = folder.parent
    new = folder / f"assess_{path.stem}.py"
    return (
        f"{file} imports from its own package (from .name import ...), and a single file has no package. Make the "
        f"file {new} with this one line, and assess that one:\n\n"
        f"    from {'.'.join(names)} import armor  # the name of your Armor\n"
    )


class OwnJob:
    seed = 1

    def __init__(self, file: str, mode: Mode | str | bool | None, repeats: int, tell: Tell) -> None:
        with redirect_stdout(sys.stderr):  # stdout is for the report
            own = load(file, mode)
        self._armor, self._said, code = own.armor, own.said, own.sha256
        # An empty list or dict of the file that a run fills is a test system in memory.
        holders = {id(held): (name, held) for name, held in vars(own.module).items() if type(held) in (list, dict)}
        self._empty = {name: held for name, held in holders.values() if not held}
        self._filled: dict[str, Any] = {}
        self._wrote: dict[str, bool] = {}  # by tool, if its test changed one of them
        self._tested: list[ToolCertResult] = []
        self._gave_up: dict[str, None] = {}  # tools that only read, after whose failure the agent wrote nothing
        self._mode, self._mode_source, self._tell, self._told = own.mode, own.mode_source, tell, set[str]()
        self.mode = own.mode
        self.mode_source = own.mode_source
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
        with redirect_stdout(sys.stderr):
            return self._run(plan, home)

    def _run(self, plan: FaultPlan, home: str) -> Trial:
        self._start_fresh()
        if self._first_before is None and self._said.state is not None:
            try:
                self._state()
            except Exception as exc:
                raise TargetError(
                    f"state failed with {type(exc).__name__}: {exc}. It must return all records of the test system as "
                    "dicts, in a list or in lists by name. None of your tools has run"
                ) from exc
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
        self._filled |= {name: copy(held) for name, held in self._empty.items() if held}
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
        if chaosbench.gave_up(Judged(trial, checked.run, checked.result)):
            self._gave_up |= dict.fromkeys(fault["tool"] for fault in trial.inputs["fault_plan"]["faults"])
        return checked

    def tests(self, normal: Sequence[Judged]) -> tuple[list[ToolCertResult], list[Check]]:
        """The calls of the agent that worked are the examples. ToolCert makes up no call for a tool that
        the agent left alone: nobody said what such a call may do."""
        with redirect_stdout(sys.stderr):
            return self._test(normal)

    def _test(self, normal: Sequence[Judged]) -> tuple[list[ToolCertResult], list[Check]]:
        results, open_ = self._tested, list[Check]()
        for name, tool in self.tools.items():
            more = dict(self._said.tool_tests.get(name, {}))
            examples = more.pop("examples", None) or _examples(name, normal)
            if not examples:
                why = "Your agent did not call it, so there was no example."
                open_ += [_open(name, check, why, "a call that works") for check in TOOL_CHECKS]
                continue
            self._start_fresh()
            definition = tool.definition
            policy = Policy((definition.side_effect,), definition.permissions)
            state = None if self._said.state is None else self._state
            settings = {"environment": "test", "policy": policy, "state": state, **more, "tool": tool, "examples": examples}
            before = {n: copy(held) for n, held in self._empty.items()}
            try:
                results.append(certify(ToolTest(**settings)))
                self._wrote[name] = self._empty != before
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
        said, runs = self._said, []
        for run in normal:
            answers = review(run.trial.events, says=said.says, max_cost_usd=said.max_cost_usd, prices=self.prices)
            runs.append((run.trial.events, answers))
        tested = [result.events for result in self._tested]
        return Advice(self.tools, said, runs, checks, tested, self._filled, self._wrote, list(self._gave_up)).items()

    def _say_once(self, text: str) -> None:
        if text not in self._told:
            self._told.add(text)
            self._tell(text)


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
