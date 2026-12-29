"""PlotArmor in guard mode between the agent of tau2-bench and the tools of its environment.

`put_in_front(environment, ...)` changes one thing: a call of the agent to a tool that writes goes through
PlotArmor's chain on its way to the tool. The agent, the simulated user, the prompts and the grading do not
know about it.

- A lookup that PlotArmor makes calls the benchmark's own lookup tool directly. It is not a message of the
  conversation, so the agent and the grader do not see it.
- A call that PlotArmor answers or refuses itself does not reach the tool. The grader plays every call of
  a conversation again on a new environment, so such a call carries the benchmark's own mark for a call
  that was not executed: `execution_status="rejected"`. The benchmark allows that mark only with its error
  flag, so each of these calls counts as one of the errors that end a conversation after ten.
- The benchmark also plays earlier messages again to set a state. That is not the agent, and passes.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

from measurements.tau2 import declarations as version_1
from measurements.tau2.declarations import Write
from plotarmor.chain import Chain
from plotarmor.interfaces import Flow, FoundEffect, Invocation, Next, Sleep, Tool, ToolError, WriteRefused
from plotarmor.schema import (
    AgentVersion,
    Decision,
    ErrorMeaning,
    Idempotency,
    Mode,
    Plane,
    ReadBack,
    RunContext,
    ShieldDecision,
    SideEffectKind,
    ToolDef,
)
from plotarmor.schema.action import normal
from plotarmor.shield import Shield, SqliteActionStore
from plotarmor.shield import sqlite as store_module

ERROR = "error"  # the one code of every answer with the error flag


def sha256_of(declared: ModuleType) -> str:
    return hashlib.sha256(Path(str(declared.__file__)).read_bytes()).hexdigest()


class AnsweredWithError(ToolError):
    """These tools answer with a message, also when they fail. The agent gets that very message."""

    def __init__(self, message: Any) -> None:
        super().__init__(ERROR, str(message.content))
        self.message = message


class Guard:
    """PlotArmor for one conversation: its own claims, and a record of what it did.

    `clock` and `wait` are for playing recorded calls again, in the time in which they were made. A run with
    a model uses the real clock and really waits.
    """

    def __init__(
        self,
        environment: Any,
        tool_message: Callable[..., Any],
        declared: ModuleType = version_1,
        *,
        clock: Callable[[], float] | None = None,
        wait: Callable[[float], None] = time.sleep,
        note: Callable[[dict[str, Any]], None] = lambda entry: None,
    ) -> None:
        self.environment, self.tool_message, self.declared = environment, tool_message, declared
        self._wait, self._note = wait, note
        self.did: list[dict[str, Any]] = []
        self.decisions: list[ShieldDecision] = []
        self.lookups, self.waited, self._slept = 0, 0.0, 0.0
        self.tools = self._tools({tool.name: tool for tool in environment.get_tools()})
        self.folder = tempfile.TemporaryDirectory(prefix="plotarmor-tau2-")
        self.store = _store(Path(self.folder.name, "claims.db"), clock)
        shield = Shield(self.store, self) if clock is None else Shield(self.store, self, clock=clock)
        self.chain = Chain(_PassOn(), _InTime(shield, self))
        self.context = RunContext(
            "tau2", "bench", "run-1", AgentVersion("agent", "1"), Plane.BUILD, Mode.GUARD, task_id="conversation-1"
        )

    def close(self) -> None:
        self.store.close()
        self.folder.cleanup()

    def record(self, body: Any) -> bool:
        self.decisions.append(body)
        return True

    def wait(self, seconds: float) -> None:
        began = time.perf_counter()
        self._wait(seconds)
        self._slept += time.perf_counter() - began
        self.waited += seconds

    # --- The tools ---

    def _tools(self, offered: Mapping[str, Any]) -> dict[str, Tool]:
        domain = self.declared.DOMAINS[self.environment.get_domain_name()]
        writes = {write.tool: write for write in domain.writes}
        if set(offered) != {*writes, *domain.reads}:
            raise ValueError(f"the declarations are for other tools: {sorted(set(offered) ^ {*writes, *domain.reads})}")
        return {name: self._tool(write, offered[name]) for name, write in writes.items()}

    def _tool(self, write: Write, offered: Any) -> Tool:
        declared = self.declared
        definition = ToolDef(
            name=write.tool,
            version=declared.VERSION,
            input_schema=offered.openai_schema["function"]["parameters"],
            side_effect=SideEffectKind.WRITE,
            timeout_ms=1000 * declared.REQUEST_S if write.identity else None,
            identity_fields=write.identity,
            content_fields=write.content,
            idempotency=Idempotency.NATURAL if write.repeatable else Idempotency.UNKNOWN,
            effect_id_field=write.effect_id,
            read_back=ReadBack(1000 * declared.SHOWS_UP_S) if write.lookup else None,
            errors={ERROR: ErrorMeaning.NO_EFFECT} if declared.AN_ERROR_WROTE_NOTHING else {},
        )

        def read_back(identity: Mapping[str, Any]) -> list[FoundEffect]:
            return list(self._effects(write, identity))

        return Tool(definition, offered, read_back if write.lookup else None)

    def _effects(self, write: Write, identity: Mapping[str, Any]) -> Iterator[FoundEffect]:
        """What the lookup shows, in PlotArmor's form. A lookup can show more than was asked for, such as
        all reservations of a user."""
        assert write.lookup is not None
        for found in write.lookup(self.read, identity):
            fields = {**identity, **found.fields}
            if all(normal(fields[name]) == identity[name] for name in write.identity):
                yield FoundEffect(found.id, fields, found.answer)

    def read(self, tool: str, **arguments: Any) -> Any:
        """A lookup of PlotArmor's own, with the benchmark's tool. It raises as the tool does."""
        self.lookups += 1
        answer = self.environment.make_tool_call(tool, requestor="assistant", **arguments)
        return json.loads(self.environment.to_json_str(answer))

    # --- One call of the agent ---

    def respond(self, call: Any, theirs: Callable[[Any], Any]) -> Any:
        """`theirs` is the benchmark's own way to the tool. It returns a message, also for an error."""
        tool = self.tools.get(call.name)
        if tool is None:  # a read, or a name that no tool has
            return theirs(call)
        began, waited, slept, lookups = time.perf_counter(), self.waited, self._slept, self.lookups
        ran: list[tuple[Any, float]] = []

        def execute() -> Any:
            started = time.perf_counter()
            message = theirs(call)
            ran.append((message, time.perf_counter() - started))
            if message.error:
                raise AnsweredWithError(message)
            return _value(message.content)

        self.decisions.clear()
        invocation = Invocation(self.context, tool, f"call-{len(self.did) + 1}", call.arguments, execute)
        refused = None
        try:
            answer = self.chain.call(invocation)
        except AnsweredWithError as error:
            message = error.message
        except WriteRefused as error:
            refused, message = error.code, self._not_executed(call, f"Error: {error}")
        else:
            message = ran[-1][0] if ran else self._not_executed(call, self.environment.to_json_str(answer))
        last = self.decisions[-1] if self.decisions else None
        spent = time.perf_counter() - began - (self._slept - slept) - sum(seconds for _, seconds in ran)
        entry = {
            "tool": call.name,
            "did": "refused" if refused else "passed" if ran else "answered",
            "decision": last.decision.value if last else None,
            "reason": last.reason if last else None,
            "again": bool(ran) and last is not None and last.decision is Decision.RUN and (last.attempt or 1) > 1,
            "lookups": self.lookups - lookups,
            "waited_s": round(self.waited - waited, 3),
            "added_ms": round(1000 * spent, 3),
        }
        self.did.append(entry)
        self._note(entry)
        return message

    def _not_executed(self, call: Any, content: str) -> Any:
        return self.tool_message(
            id=call.id, role="tool", requestor=call.requestor, content=content, error=True, execution_status="rejected"
        )


def _value(content: Any) -> Any:
    try:
        return json.loads(content)
    except (TypeError, ValueError):
        return content


def _store(path: Path, clock: Callable[[], float] | None) -> SqliteActionStore:
    if clock is None:
        return SqliteActionStore(path)
    if "clock" in inspect.signature(SqliteActionStore).parameters:
        return SqliteActionStore(path, clock=clock)  # type: ignore[call-arg]
    # The store of today has no clock of its own to set. Until it has one, a replay sets that of the module.
    store_module._steady_ms = lambda: int(clock() * 1000)  # type: ignore[attr-defined]
    return SqliteActionStore(path)


class _PassOn:
    """In place of the recorder: the benchmark keeps its own record."""

    def handle(self, call: Invocation) -> Flow:
        return (yield Next(call))


class _InTime:
    """Counts the time that PlotArmor waits, and lets a replay wait in its own time."""

    def __init__(self, shield: Shield, guard: Guard) -> None:
        self.shield, self.guard = shield, guard

    def handle(self, call: Invocation) -> Flow:
        flow = self.shield.handle(call)
        value: Any = None
        error: BaseException | None = None
        while True:
            try:
                step = flow.send(value) if error is None else flow.throw(error)
            except StopIteration as done:
                return done.value
            value = error = None
            if isinstance(step, Sleep):
                self.guard.wait(step.seconds)
                continue
            try:
                value = yield step
            except BaseException as exc:  # noqa: BLE001 - the Shield decides what to do with it
                error = exc


def put_in_front(environment: Any, tool_message: Callable[..., Any], declared: ModuleType = version_1, **more: Any) -> Guard:
    """Gives `environment` a class of its own, in which the calls of the agent pass PlotArmor. Read
    `guard.did` at the end, and then close the guard."""
    guard = Guard(environment, tool_message, declared, **more)

    class Guarded(type(environment)):  # type: ignore[misc]
        _setting_a_state = 0

        def get_response(self, message: Any) -> Any:
            if self._setting_a_state or message.requestor != "assistant":
                return super().get_response(message)
            return guard.respond(message, super().get_response)

        def set_state(self, *args: Any, **kwargs: Any) -> Any:
            self._setting_a_state += 1
            try:
                return super().set_state(*args, **kwargs)
            finally:
                self._setting_a_state -= 1

    environment.__class__ = Guarded
    return guard
