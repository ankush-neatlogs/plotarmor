"""A bounded adapter for an agent that is a local command over a small JSON Lines protocol."""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from typing import Any, BinaryIO, cast

from plotarmor.interfaces import AgentTool
from plotarmor.schema import AgentResult, AgentVersion, ErrorInfo, ExitStatus, ModelUsage

MAX_LINE_BYTES = 1_000_000
TERMINATE_GRACE_SECONDS = 0.5
POLL_SECONDS = 0.02
SAFE_ENVIRONMENT = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "PATHEXT",
)


class CommandAgent:
    """Run a local command as an `AgentAdapter`.

    The command is an argument sequence and never runs through a shell. Only a small allowlist of
    environment variables is passed to it. stdin and stdout speak JSON Lines, one object on each
    line. The command writes `tool_call` and `final` events. The adapter returns its actual exit
    status, final answer and reported usage, and gives unknown usage and costs as None.
    """

    def __init__(self, version: AgentVersion, command: Sequence[str]) -> None:
        if isinstance(command, (str, bytes)):
            raise TypeError("command must be a sequence of arguments, not a string.")
        arguments = tuple(command)
        if not arguments or any(not isinstance(part, str) or not part for part in arguments):
            raise ValueError("command must contain at least one non-empty string argument.")
        self._version = version
        self._command = arguments
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._process: subprocess.Popen[bytes] | None = None

    def version(self) -> AgentVersion:
        return self._version

    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            process = self._process
        if process is not None:
            _terminate(process)

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        self._stopped.clear()
        if deadline_ms <= 0:
            return self._result(ExitStatus.TIMED_OUT)
        ends_at = time.monotonic() + deadline_ms / 1000
        try:
            request = _encode(
                {
                    "type": "run",
                    "message": message,
                    "tools": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "input_schema": tool.input_schema,
                        }
                        for tool in tools
                    ],
                }
            )
        except (TypeError, ValueError) as error:
            return self._failed("invalid_input", f"The run input is not valid JSON: {error}.")
        try:
            process = subprocess.Popen(
                list(self._command),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                env=_environment(),
                start_new_session=os.name == "posix",
            )
        except OSError as error:
            return self._failed("start_failed", f"The command could not start: {error}.")
        with self._lock:
            self._process = process
        if self._stopped.is_set():
            _finish(process, ())
            self._release(process)
            return self._result(ExitStatus.STOPPED)
        out: queue.Queue[tuple[str, str]] = queue.Queue()
        readers = (
            threading.Thread(target=_read_stdout, args=(process.stdout, out), daemon=True),
            threading.Thread(target=_read_stderr, args=(process.stderr,), daemon=True),
        )
        for reader in readers:
            reader.start()
        try:
            return self._converse(process, request, tools, out, ends_at)
        finally:
            _finish(process, readers)
            self._release(process)

    def _converse(
        self,
        process: subprocess.Popen[bytes],
        request: bytes,
        tools: Sequence[AgentTool],
        out: queue.Queue[tuple[str, str]],
        ends_at: float,
    ) -> AgentResult:
        by_name = {tool.name: tool for tool in tools}
        _write(process, request)
        final_seen = False
        final_message: str | None = None
        final_usage: tuple[ModelUsage, ...] | None = None
        stdout_done = False
        stdin_open = True
        while True:
            if self._stopped.is_set():
                return self._result(ExitStatus.STOPPED)
            if time.monotonic() >= ends_at:
                return self._result(ExitStatus.TIMED_OUT)
            code = process.poll()
            if final_seen and code is not None:
                if code == 0:
                    return AgentResult(ExitStatus.COMPLETED, self._version, final_message, final_usage)
                return AgentResult(
                    ExitStatus.FAILED,
                    self._version,
                    None,
                    final_usage,
                    ErrorInfo("exit_status", f"The command exited with status {code}."),
                )
            if not final_seen and stdout_done and code is not None:
                if code != 0:
                    return AgentResult(
                        ExitStatus.FAILED,
                        self._version,
                        None,
                        None,
                        ErrorInfo("exit_status", f"The command exited with status {code}."),
                    )
                return self._malformed("The command ended without a final result.")
            try:
                kind, payload = out.get(timeout=POLL_SECONDS)
            except queue.Empty:
                continue
            if kind == "stdout_eof":
                stdout_done = True
                continue
            if kind == "malformed":
                return self._malformed(payload)
            if final_seen:
                return self._malformed("The command wrote data after its final result.")
            try:
                event = _decode(payload)
            except ValueError as error:
                return self._malformed(str(error))
            event_type = event.get("type")
            if event_type == "final":
                parsed = _parse_final(event)
                if isinstance(parsed, str):
                    return self._malformed(parsed)
                final_message, final_usage = parsed
                final_seen = True
                if stdin_open:
                    _close_stdin(process)
                    stdin_open = False
            elif event_type == "tool_call":
                parsed_call = _parse_tool_call(event)
                if isinstance(parsed_call, str):
                    return self._malformed(parsed_call)
                call_id, name, arguments = parsed_call
                if self._stopped.is_set():
                    return self._result(ExitStatus.STOPPED)
                if time.monotonic() >= ends_at:
                    return self._result(ExitStatus.TIMED_OUT)
                response = _call_tool_before(
                    by_name, call_id, name, arguments, ends_at, self._stopped
                )
                if self._stopped.is_set():
                    return self._result(ExitStatus.STOPPED)
                if response is None or time.monotonic() >= ends_at:
                    return self._result(ExitStatus.TIMED_OUT)
                _write(process, _encode(response))
            else:
                return self._malformed("The command wrote an event that is not tool_call or final.")

    def _release(self, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            if self._process is process:
                self._process = None

    def _result(self, status: ExitStatus) -> AgentResult:
        return AgentResult(status, self._version, None, None)

    def _failed(self, code: str, message: str) -> AgentResult:
        return AgentResult(ExitStatus.FAILED, self._version, None, None, ErrorInfo(code, message))

    def _malformed(self, message: str) -> AgentResult:
        return self._failed("malformed_result", message)


def _environment() -> dict[str, str]:
    return {name: os.environ[name] for name in SAFE_ENVIRONMENT if name in os.environ}


def _encode(payload: object) -> bytes:
    return (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")


def _write(process: subprocess.Popen[bytes], data: bytes) -> bool:
    if process.stdin is None:
        return False
    try:
        process.stdin.write(data)
        process.stdin.flush()
        return True
    except (BrokenPipeError, OSError, ValueError):
        return False


def _close_stdin(process: subprocess.Popen[bytes]) -> None:
    if process.stdin is None:
        return
    try:
        process.stdin.close()
    except (OSError, ValueError):
        pass


def _read_stdout(stream: BinaryIO | None, out: queue.Queue[tuple[str, str]]) -> None:
    try:
        if stream is not None:
            while True:
                raw = stream.readline(MAX_LINE_BYTES + 1)
                if not raw:
                    break
                if len(raw) > MAX_LINE_BYTES:
                    out.put(("malformed", "The command wrote more than the line limit."))
                    break
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    out.put(("malformed", "The command wrote output that is not UTF-8."))
                    break
                out.put(("line", text))
    except (OSError, ValueError):
        pass
    finally:
        out.put(("stdout_eof", ""))


def _read_stderr(stream: BinaryIO | None) -> None:
    if stream is None:
        return
    try:
        while stream.read(4096):
            pass
    except (OSError, ValueError):
        pass


def _decode(line: str) -> dict[str, Any]:
    stripped = line.strip()
    if not stripped:
        raise ValueError("The command wrote an empty result line.")
    try:
        value = json.loads(stripped)
    except json.JSONDecodeError as error:
        raise ValueError("The command wrote a result that is not JSON.") from error
    if not isinstance(value, dict):
        raise ValueError("The command wrote a result that is not a JSON object.")
    return cast(dict[str, Any], value)


def _parse_final(event: Mapping[str, Any]) -> tuple[str, tuple[ModelUsage, ...] | None] | str:
    message = event.get("message")
    if not isinstance(message, str):
        return "The final result must have a string message."
    try:
        usage = _parse_usage(event.get("usage"))
    except ValueError as error:
        return f"The final result has invalid usage: {error}."
    return message, usage


def _parse_usage(value: Any) -> tuple[ModelUsage, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError("usage must be a list or null")
    turns: list[ModelUsage] = []
    for index, item in enumerate(value, 1):
        if not isinstance(item, dict):
            raise ValueError("each usage item must be an object")
        model = item.get("model")
        if not isinstance(model, str) or not model:
            raise ValueError("each usage item needs a non-empty model")
        raw_id = item.get("usage_id")
        if raw_id is None:
            usage_id = f"usage-{index}"
        elif isinstance(raw_id, str) and raw_id:
            usage_id = raw_id
        else:
            raise ValueError("usage_id must be a non-empty string or null")
        chose = item.get("chose", [])
        if not isinstance(chose, list) or any(not isinstance(entry, str) for entry in chose):
            raise ValueError("chose must be a list of strings")
        turns.append(
            ModelUsage(
                usage_id=usage_id,
                model=model,
                input_tokens=_optional_count(item.get("input_tokens"), "input_tokens"),
                output_tokens=_optional_count(item.get("output_tokens"), "output_tokens"),
                cached_input_tokens=_optional_count(item.get("cached_input_tokens"), "cached_input_tokens"),
                cost_microusd=_optional_count(item.get("cost_microusd"), "cost_microusd"),
                chose=tuple(chose),
            )
        )
    return tuple(turns)


def _optional_count(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer or null")
    return value


def _parse_tool_call(event: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]] | str:
    call_id = event.get("id")
    name = event.get("name")
    arguments = event.get("arguments")
    if not isinstance(call_id, str) or not call_id:
        return "A tool_call needs a non-empty string id."
    if not isinstance(name, str) or not name:
        return "A tool_call needs a non-empty string name."
    if not isinstance(arguments, dict):
        return "A tool_call needs an arguments object."
    return call_id, name, cast(dict[str, Any], arguments)


def _call_tool_before(
    by_name: Mapping[str, AgentTool],
    call_id: str,
    name: str,
    arguments: Mapping[str, Any],
    ends_at: float,
    stopped: threading.Event,
) -> dict[str, Any] | None:
    completed = threading.Event()
    results: list[dict[str, Any]] = []

    def call() -> None:
        try:
            results.append(_call_tool(by_name, call_id, name, arguments))
        finally:
            completed.set()

    threading.Thread(target=call, daemon=True).start()
    while True:
        remaining = ends_at - time.monotonic()
        if remaining <= 0:
            return None
        if completed.wait(min(remaining, POLL_SECONDS)):
            return results[0] if results else None
        if stopped.is_set():
            return None


def _call_tool(
    by_name: Mapping[str, AgentTool], call_id: str, name: str, arguments: Mapping[str, Any]
) -> dict[str, Any]:
    tool = by_name.get(name)
    if tool is None:
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": False,
            "error": {"type": "UnknownTool", "message": f"There is no tool {name}."},
        }
    try:
        result = tool.call(**arguments)
    except Exception as error:  # noqa: BLE001 - a tool fault goes to the command as a result
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": False,
            "error": {"type": type(error).__name__, "message": str(error)},
        }
    try:
        json.dumps(result)
    except (TypeError, ValueError) as error:
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": False,
            "error": {"type": type(error).__name__, "message": str(error)},
        }
    return {"type": "tool_result", "id": call_id, "ok": True, "result": result}


def _terminate(process: subprocess.Popen[bytes]) -> None:
    if os.name == "posix":
        _terminate_group(process)
        return
    _terminate_process(process)


def _terminate_group(process: subprocess.Popen[bytes]) -> None:
    group = process.pid
    process.poll()
    if not _group_alive(group):
        return
    _kill_group(group, signal.SIGTERM)
    _wait_for_group(group, process, TERMINATE_GRACE_SECONDS)
    if not _group_alive(group):
        return
    _kill_group(group, getattr(signal, "SIGKILL", signal.SIGTERM))
    _wait_for_group(group, process, TERMINATE_GRACE_SECONDS)


def _group_alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _kill_group(group: int, number: int) -> None:
    try:
        os.killpg(group, number)
    except (ProcessLookupError, PermissionError):
        pass


def _wait_for_group(group: int, process: subprocess.Popen[bytes], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while _group_alive(group):
        process.poll()
        if time.monotonic() >= deadline:
            return
        time.sleep(POLL_SECONDS)


def _terminate_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        process.send_signal(signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=TERMINATE_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            pass


def _finish(process: subprocess.Popen[bytes], readers: Sequence[threading.Thread]) -> None:
    _close_stdin(process)
    _terminate(process)
    for reader in readers:
        reader.join(timeout=1)
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            try:
                stream.close()
            except (OSError, ValueError):
                pass
