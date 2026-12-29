"""The adapter for an agent that is a Python function in this process."""

from __future__ import annotations

import inspect
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from plotarmor.interfaces import AgentTool
from plotarmor.schema import AgentResult, AgentVersion, ErrorInfo, ExitStatus, ModelUsage


@dataclass(frozen=True, slots=True)
class Answer:
    """What the function returns. `text` is the agent's last message, None if it gave none. `usage`
    None means that it cannot tell. `failed` says why a run ended without an answer."""

    text: str | None
    usage: tuple[ModelUsage, ...] | None = None
    failed: str | None = None


class _Ended(BaseException):
    """Unwinds the agent at its next tool call. An agent's loop catches Exception, so this is none."""


class InProcessAgent:
    """`function(message, tools)` runs the agent and returns an `Answer`.

    The function runs on the caller's thread, so the tools see the run that the caller started. It
    cannot be interrupted from outside: after `stop()` or the deadline, the next tool call ends it,
    and that call does not reach the tool. Give an async agent as a function that runs it to its end:
    `lambda message, tools: asyncio.run(agent(message, tools))`.
    """

    def __init__(self, version: AgentVersion, function: Callable[[str, Sequence[AgentTool]], Answer]) -> None:
        self._version, self._function = version, function
        self._stopped = threading.Event()

    def version(self) -> AgentVersion:
        return self._version

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        self._stopped.clear()
        ends_at = time.monotonic() + deadline_ms / 1000

        def checked(tool: AgentTool) -> AgentTool:
            def call(**arguments: Any) -> Any:
                if self._stopped.is_set() or time.monotonic() > ends_at:
                    raise _Ended
                return tool.call(**arguments)

            return replace(tool, call=call)

        try:
            answer = self._function(message, [checked(tool) for tool in tools])
        except _Ended:
            status = ExitStatus.STOPPED if self._stopped.is_set() else ExitStatus.TIMED_OUT
            return AgentResult(status, self._version, None, None)
        except Exception as exc:  # noqa: BLE001 - a fault of the agent is a result, not an error here
            error = ErrorInfo(type(exc).__name__, str(exc))
            return AgentResult(ExitStatus.FAILED, self._version, None, None, error)
        if inspect.isawaitable(answer):
            if inspect.iscoroutine(answer):
                answer.close()
            raise TypeError(
                "the function of this InProcessAgent is async, so the agent has not run. Give one that runs it to its "
                "end: lambda message, tools: asyncio.run(agent(message, tools))"
            )
        if answer.failed is not None:
            error = ErrorInfo(answer.failed, f"The agent ended without an answer: {answer.failed}.")
            return AgentResult(ExitStatus.FAILED, self._version, answer.text, answer.usage, error)
        return AgentResult(ExitStatus.COMPLETED, self._version, answer.text, answer.usage)

    def stop(self) -> None:
        self._stopped.set()
