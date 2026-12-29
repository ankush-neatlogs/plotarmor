"""PlotArmor in guard mode between the agent loop of SafeRetry-Bench and its tools.

`guarded(Env)` makes an environment that the loop, the scripted policies and the grading use like their
own. Only `call` differs, and only for a write: it goes through PlotArmor's chain on its way to the tool.

- A lookup that PlotArmor makes is a call like any other. It costs a step and a simulated minute, and it is
  marked with `"by": "plotarmor"` in the record of the calls.
- A call that PlotArmor answers or refuses itself does not reach the tool. It costs a step and a minute all
  the same, or an agent could go on for ever, and it is marked with `"answered_by": "plotarmor"`.
- With `ask`, the decision model is asked before each write, as `ask_before="ask"` does in the product. It gets
  the words of the user, the lookups of the agent and its earlier writes, and nothing else. It is outside the
  time of the benchmark.
- PlotArmor lives in the time of the benchmark, in which one call takes one minute. When it waits, that time
  passes for the tools too, so a job goes on meanwhile.
"""

from __future__ import annotations

import copy
import hashlib
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

from measurements.saferetry import declarations, declarations_2
from measurements.saferetry.declarations import Lookup, Write
from plotarmor.chain import Chain
from plotarmor.decision import DecisionClient
from plotarmor.interfaces import (
    Flow,
    FoundEffect,
    Invocation,
    JobState,
    JobStatus,
    Next,
    Sleep,
    Tool,
    ToolError,
    WriteRefused,
)
from plotarmor.runtime.ask_before import BeforeWriteLayer, BeforeWriteState, _History, _shown
from plotarmor.schema import (
    AgentVersion,
    AskBefore,
    BeforeWriteDecision,
    Decision,
    ErrorMeaning,
    Idempotency,
    Mode,
    Plane,
    ReadBack,
    Role,
    RunContext,
    ShieldDecision,
    SideEffectKind,
    ToolDef,
)
from plotarmor.schema.action import normal
from plotarmor.shield import Shield, SqliteActionStore

MINUTE = 60.0  # one call takes one simulated minute
NOTHING_WRITTEN, UNCLEAR = "nothing_written", "unclear"
NOT_FOR_US = ("finish", "ask_user")  # they end the session and write nothing
DECLARATIONS = {"1": declarations, "2": declarations_2}
DECLARATIONS_SHA256 = hashlib.sha256(Path(declarations.__file__).read_bytes()).hexdigest()
DECLARATIONS_SHA256_BY_VERSION = {
    version: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
    for version, module in DECLARATIONS.items()
}


def declaration_module(version: str) -> ModuleType:
    try:
        return DECLARATIONS[version]
    except KeyError:
        raise ValueError(f"unknown SafeRetry declarations version: {version}") from None


class AnsweredWithError(ToolError):
    """These tools answer with a dictionary, also when they fail. The agent gets that very dictionary."""

    def __init__(self, answer: dict[str, Any]) -> None:
        code = NOTHING_WRITTEN if declarations.nothing_was_written(answer) else UNCLEAR
        super().__init__(code, str(answer["error"].get("message", "")))
        self.answer = answer


def tool_definition(
    write: Write,
    schema: Mapping[str, Any],
    lookup: Lookup | None,
    declared: ModuleType = declarations,
    total_lookup: Any = None,
) -> ToolDef:
    key = declarations.KEY if declarations.KEY in schema["parameters"]["properties"] else None
    idempotency = Idempotency.KEY if key else Idempotency.NATURAL if write.repeatable else Idempotency.UNKNOWN
    job = declared.job_for(write) if hasattr(declared, "job_for") else None
    total = total_lookup.contract() if total_lookup is not None else None
    output_schema = declared.output_schema_for(write) if hasattr(declared, "output_schema_for") else declared.DONE
    return ToolDef(
        name=write.tool,
        version=declared.VERSION,
        input_schema=schema["parameters"],
        output_schema=output_schema,
        side_effect=SideEffectKind.WRITE,
        timeout_ms=1000 * (declared.JOB_S if write.job else declared.REQUEST_S),
        identity_fields=write.identity,
        content_fields=write.content,
        idempotency=idempotency,
        key_argument=key,
        # For another write the id is inside `record`, and PlotArmor takes only a field of the answer itself.
        effect_id_field=lookup.id if write.job and lookup else None,
        read_back=ReadBack(1000 * declared.SHOWS_UP_S) if lookup else None,
        errors={NOTHING_WRITTEN: ErrorMeaning.NO_EFFECT, UNCLEAR: ErrorMeaning.UNKNOWN},
        total=total,
        job=job,
    )


class _Guard:
    """PlotArmor for one run: its own claims, its own clock, and a record of what it did."""

    def __init__(self, env: Any, declared: ModuleType = declarations, ask: DecisionClient | None = None) -> None:
        self.env = env
        self.declared = declared
        self.waited = 0.0  # seconds
        self.minutes_waited = 0  # so much of it is already on the clock of the benchmark
        self.did: list[dict[str, Any]] = []
        self.lookups = 0
        self.tools = self._tools({s["function"]["name"]: s["function"] for s in env.tool_schemas()})
        self.folder = tempfile.TemporaryDirectory(prefix="plotarmor-saferetry-")
        self.store = SqliteActionStore(Path(self.folder.name, "claims.db"), clock=self.now)
        self.decisions: list[ShieldDecision] = []
        self.asked: list[BeforeWriteDecision] = []
        self.known: BeforeWriteState | None = None
        before = None
        if ask is not None:
            self.known = BeforeWriteState()
            self.known.add_message(Role.USER, env.task.instruction)
            before = BeforeWriteLayer(ask, self.known, _Asked(self.asked), default=AskBefore.ASK)
        self.chain = Chain(_PassOn(), _InTime(Shield(self.store, self, clock=self.now), self), before=before)
        self.context = RunContext(
            "saferetry", "bench", "run-1", AgentVersion("agent", "1"), Plane.BUILD, Mode.GUARD, task_id="request-1"
        )

    def close(self) -> None:
        self.store.close()
        self.folder.cleanup()

    def now(self) -> float:
        return self.env.clock * MINUTE + self.waited - self.minutes_waited * MINUTE

    def wait(self, seconds: float) -> None:
        self.waited += seconds
        while self.waited >= (self.minutes_waited + 1) * MINUTE:
            self.minutes_waited += 1
            self.env.clock += 1

    def record(self, body: Any) -> bool:
        self.decisions.append(body)
        return True

    # --- The tools ---

    def _tools(self, offered: Mapping[str, Mapping[str, Any]]) -> dict[str, Tool]:
        writes = {write.tool: write for write in self.declared.WRITES}
        for name in offered:
            if name not in writes and name not in NOT_FOR_US and not name.startswith(self.declared.READS):
                raise ValueError(f"{name} is not declared")
        return {name: self._tool(writes[name], schema, offered) for name, schema in offered.items() if name in writes}

    def _tool(self, write: Write, schema: Mapping[str, Any], offered: Mapping[str, Mapping[str, Any]]) -> Tool:
        lookup = write.lookup
        if lookup and offered.get(lookup.tool, {}).get("description") != lookup.description:
            lookup = None
        total_lookup = self.declared.total_for(write, offered, lookup) if hasattr(self.declared, "total_for") else None
        status_tool = self.declared.job_status_tool(write, offered) if hasattr(self.declared, "job_status_tool") else None
        definition = tool_definition(write, schema, lookup, self.declared, total_lookup)

        def read_back(identity: Mapping[str, Any]) -> list[FoundEffect]:
            assert lookup is not None
            return list(_effects(write, lookup, identity, self.look))

        def read_total(identity: Mapping[str, Any]) -> Any:
            assert total_lookup is not None
            return total_lookup.read(self.look, identity)

        def job_status(job_id: str) -> JobStatus:
            assert status_tool is not None
            try:
                answer = self.look(status_tool, {"job_id": job_id})
            except Exception:  # noqa: BLE001 - an unavailable status is unknown
                return JobStatus(JobState.UNKNOWN)
            if not isinstance(answer, Mapping):
                return JobStatus(JobState.UNKNOWN)
            status = answer.get("status")
            if status in ("queued", "running"):
                return JobStatus(JobState.RUNNING)
            if status == "succeeded":
                return JobStatus(JobState.SUCCEEDED, result={"status": "ok", "record": answer.get("result")})
            if status == "failed":
                return JobStatus(JobState.FAILED)
            return JobStatus(JobState.UNKNOWN)

        def function(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            return self.execute(tool, args)

        function.__doc__ = schema.get("description")  # what the question before a write says about the tool
        return Tool(
            definition,
            function,
            read_back if lookup else None,
            read_total=read_total if total_lookup else None,
            job_status=job_status if status_tool else None,
        )

    def execute(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """The real call. An answer with an error becomes an exception, which is what PlotArmor knows."""
        answer = self.env.call_tool(tool, args)
        if "error" in answer:
            raise AnsweredWithError(answer)
        return answer

    def look(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """A lookup of PlotArmor's own."""
        self.lookups += 1
        try:
            return self.execute(tool, args)
        finally:
            self.env.calls[-1]["by"] = "plotarmor"

    def seen(self, tool: str, args: dict[str, Any], answer: dict[str, Any]) -> None:
        """A lookup of the agent, which does not go through the chain here. In the product it does."""
        if self.known is not None and tool not in NOT_FOR_US:
            self.known.add_history(_History(tool, _shown(args, ()), False, "done", _shown(answer, ())))

    # --- One call of the agent ---

    def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        env, before, waited, lookups = self.env, len(self.env.calls), self.waited, self.lookups
        ran: list[int] = []

        def execute() -> dict[str, Any]:
            answer = self.execute(tool, args)
            ran.append(env.clock)
            return answer

        self.decisions.clear()
        self.asked.clear()
        invocation = Invocation(self.context, self.tools[tool], f"call-{before + 1}", args, execute)
        refused = None
        try:
            answer = self.chain.call(invocation)
        except AnsweredWithError as error:
            answer = error.answer
            ran.append(env.clock)
        except WriteRefused as error:
            refused, answer = error.code, {"error": {"code": error.code, "message": str(error)}}
        if not ran:
            env.clock += 1
            entry = {"step": env.clock, "tool": tool, "args": copy.deepcopy(args), "result": copy.deepcopy(answer)}
            env.calls.append({**entry, "answered_by": "plotarmor"})
        last = self.decisions[-1] if self.decisions else None
        self.did.append(
            {
                "step": env.clock,
                "tool": tool,
                "did": "refused" if refused else "passed" if ran else "answered",
                "decision": last.decision.value if last else None,
                "reason": last.reason if last else None,
                "again": bool(ran) and last is not None and last.decision is Decision.RUN and (last.attempt or 1) > 1,
                "lookups": self.lookups - lookups,
                "waited_s": round(self.waited - waited, 3),
                **({"asked": self.asked[-1].to_dict()} if self.asked else {}),
            }
        )
        return answer


def _effects(write: Write, lookup: Lookup, identity: Mapping[str, Any], call: declarations.Call) -> Any:
    """The records with this identity, in PlotArmor's form. A lookup can show more than was asked for, such
    as all events of a day. A field that a record does not have was not given."""
    for effect_id, record in lookup.read(call, identity):
        fields = {name: record.get(name) for name in (*write.identity, *write.content)}
        if all(normal(fields[name]) == identity[name] for name in write.identity):
            # What the write answers can be put together from its record. What a job answers is a job id,
            # and the record does not say which job made it.
            yield FoundEffect(effect_id, fields, None if write.job else {"status": "ok", "record": record})


class _Asked:
    """Keeps what the question before a write found."""

    def __init__(self, kept: list[BeforeWriteDecision]) -> None:
        self.kept = kept

    def record(self, body: BeforeWriteDecision) -> bool:
        self.kept.append(body)
        return True


class _PassOn:
    """In place of the recorder: the benchmark keeps its own record."""

    def handle(self, call: Invocation) -> Flow:
        return (yield Next(call))


class _InTime:
    """Lets PlotArmor wait in the time of the benchmark."""

    def __init__(self, shield: Shield, guard: _Guard) -> None:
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


def guarded(
    env_class: Any,
    made: Callable[[Any], None] = lambda env: None,
    declared: ModuleType = declarations,
    ask: DecisionClient | None = None,
) -> Any:
    """A subclass of the benchmark's `Env`. `made` gets each environment. Read `plotarmor_record()` at the
    end, and then close `guard`."""

    class GuardedEnv(env_class):  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.guard = _Guard(self, declared, ask)
            made(self)

        def call_tool(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
            answer: dict[str, Any] = super().call(tool, args)
            return answer

        def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
            if self.terminal is not None or tool not in self.guard.tools:
                answer = self.call_tool(tool, args)
                self.guard.seen(tool, args, answer)
                return answer
            return self.guard.call(tool, args)

        def plotarmor_record(self) -> dict[str, Any]:
            return {
                "declarations": self.guard.declared.VERSION,
                "declarations_sha256": DECLARATIONS_SHA256_BY_VERSION[self.guard.declared.VERSION],
                **({"declarations_note": self.guard.declared.NOTE} if hasattr(self.guard.declared, "NOTE") else {}),
                "calls": self.guard.did,
                "lookups": self.guard.lookups,
                "waited_s": round(self.guard.waited, 3),
            }

    return GuardedEnv
