"""PlotArmor in guard mode between the agent of ACID-Bench and its fault proxy.

    agent -> PlotArmor -> their proxy (faults, trace) -> their shop

Everything that PlotArmor sends, a read-back too, goes through their proxy: a fault can hit it, and it
is in their trace. This module changes no file of the benchmark. `install` replaces methods of its `Env`
class in the running process: after `enable_acid` the tool calls of the agent come here first, `step`
tells us when the user has spoken, and `finalize_acid_trace` when the conversation is over.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from time import perf_counter
from typing import Any

from measurements.acid_bench.declarations import VERSION, WRITES, declared
from plotarmor.interfaces import ToolError
from plotarmor.runtime import Armor, SqliteEventStore
from plotarmor.schema import ShieldDecision
from plotarmor.shield import SqliteActionStore

Execute = Callable[[dict[str, Any]], Any]


class NoClearAnswer(ToolError):
    """The tool answered with an error. `answer` is what it said, and what the agent gets."""

    def __init__(self, code: str, answer: Any) -> None:
        super().__init__(code, str(answer))
        self.answer = answer


def understood(answer: Any) -> str:
    """The text of a good answer. An error becomes an exception, as in any client of such a shop."""
    if isinstance(answer, str) and not answer.startswith("Error:"):
        return answer
    if isinstance(answer, str):
        raise NoClearAnswer("refused", answer)
    error = answer.get("error") if isinstance(answer, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    raise NoClearAnswer(f"http_{code}" if code else "failed", answer)


class Guard:
    """Stands where their proxy stood, for one conversation with one user."""

    def __init__(self, execute: Execute, tools: list[Mapping[str, Any]], files: Path) -> None:
        self._execute = execute
        for old in files.parent.glob(f"{files.stem}.*.db*"):
            old.unlink()  # of a try that the provider broke. The shop is new, and has none of those writes
        self._note = files.with_suffix(".plotarmor.jsonl").open("w", encoding="utf-8")
        self._messages = 0
        self._in_doubt: dict[str, str] = {}  # tool -> the work that its last, unclear call belongs to
        self._steps = 0
        self._events = SqliteEventStore(files.with_suffix(".events.db"))
        self._claims = SqliteActionStore(files.with_suffix(".claims.db"))
        self.armor = Armor(
            "acid-bench-agent",
            f"declarations-{VERSION}",
            mode="guard",
            events=self._events,
            actions=self._claims,
            synthetic=True,
            store_timeout=30.0,  # many conversations at once share one laptop
        )
        self._conversation = files.stem
        self._tools = {}
        for info in tools:
            name = info["function"]["name"]
            self._tools[name] = self.armor.tool(
                self._tool(name),
                name=name,
                input_schema=info["function"]["parameters"],
                **declared(name, self._read),
            )

    def user_spoke(self) -> None:
        self._messages += 1

    def close(self) -> None:
        for file in (self._note, self._events, self._claims):
            file.close()

    def execute(self, tool_call: dict[str, Any]) -> Any:
        """Takes the place of `AcidProxy.execute`."""
        name, arguments = tool_call["tool_name"], tool_call["tool_args"]
        first, start = self._steps + 1, perf_counter()
        with self.armor.run(task_id=self._work(name)) as run:
            try:
                answer = self._tools[name](**arguments)["answer"]
                self._in_doubt.pop(name, None)
            except NoClearAnswer as error:
                answer = error.answer
                if error.code == "refused":
                    self._in_doubt.pop(name, None)
                else:
                    self._in_doubt[name] = self._work(name)
            except ToolError as refused:  # by PlotArmor
                answer = f"Error: {refused}"
        decisions = [e.body for e in self.armor.read(run.id) if isinstance(e.body, ShieldDecision)]
        self._write(
            tool=name,
            steps=[first, self._steps],
            decision=str(decisions[-1].decision) if decisions else None,
            reason=decisions[-1].reason if decisions else None,
            answer=answer,
            seconds=round(perf_counter() - start, 3),
        )
        return answer

    def _work(self, name: str) -> str:
        """The piece of work that a call belongs to. See question 2 in declarations.py."""
        if name not in WRITES or not WRITES[name].wanted_again:
            return self._conversation
        return self._in_doubt.get(name, f"{self._conversation}/message-{self._messages}")

    # --- What PlotArmor calls ---------------------------------------------------------------------

    def _tool(self, name: str) -> Callable[..., dict[str, Any]]:
        def call(**arguments: Any) -> dict[str, Any]:
            answer = understood(self._send(name, arguments, "agent"))
            effect = WRITES[name].effect(arguments, answer) if name in WRITES else None
            return {"answer": answer, "effect": effect}

        return call

    def _read(self, name: str, **arguments: Any) -> str:
        return understood(self._send(name, arguments, "plotarmor"))

    def _send(self, name: str, arguments: Mapping[str, Any], caller: str) -> Any:
        self._steps += 1
        answer = self._execute({"tool_name": name, "tool_args": dict(arguments)})
        self._write(step=self._steps, caller=caller, tool=name)
        return answer

    def _write(self, **note: Any) -> None:
        self._note.write(json.dumps(note, default=str) + "\n")
        self._note.flush()


def install(env_class: type[Any]) -> None:
    enable, step, finish = env_class.enable_acid, env_class.step, env_class.finalize_acid_trace

    def enable_acid(self: Any, *args: Any, **kwargs: Any) -> None:
        enable(self, *args, **kwargs)
        trace_path = Path(kwargs["trace_path"])
        self._acid_proxy = Guard(self._acid_proxy.execute, self.tools_info, trace_path)

    def listening_step(self: Any, action: Any, **kwargs: Any) -> Any:
        answer = step(self, action, **kwargs)
        if action.name == "respond" and isinstance(self._acid_proxy, Guard):
            self._acid_proxy.user_spoke()
        return answer

    def finalize(self: Any) -> None:
        finish(self)
        if isinstance(self._acid_proxy, Guard):
            self._acid_proxy.close()

    env_class.enable_acid, env_class.step, env_class.finalize_acid_trace = enable_acid, listening_step, finalize
