"""A bounded adapter for an agent that is a local command over a small JSON Lines protocol."""

from __future__ import annotations

import contextvars
import json
import math
import os
import queue
import re
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from io import BufferedReader
from pathlib import Path
from typing import Any, BinaryIO, cast

from plotarmor.agents.stopping import Runs, Stop
from plotarmor.contract import NOT_BLANK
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
    "SYSTEMROOT",
    "PATHEXT",
)


class CommandAgent:
    """Run a local command as an `AgentAdapter`.

    The command is an argument sequence and never runs through a shell. Only a small allowlist of
    environment variables is passed to it. Each run has a new, empty working folder, so the command does
    not see where the records of a trial are, nor from their names what it runs under. An argument
    that names a file is made absolute for that. stdin and stdout speak JSON Lines, one object on each
    line. The command writes `tool_call`, `final` and `error` events. The adapter returns its actual
    exit status, final answer and reported usage, and gives unknown usage and costs as None.
    """

    def __init__(self, version: AgentVersion, command: Sequence[str]) -> None:
        if isinstance(command, (str, bytes)):
            raise TypeError("command must be a sequence of arguments, not a string.")
        arguments = tuple(command)
        if not arguments or any(not isinstance(part, str) or not part for part in arguments):
            raise ValueError("command must contain at least one non-empty string argument.")
        self._version = version
        self._command = tuple(absolute(part) for part in arguments)
        self._runs = Runs()

    def version(self) -> AgentVersion:
        return self._version

    def stop(self) -> None:
        self._runs.stop()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        with self._runs.one() as stopped, run_folder() as folder:
            return self.run_in(folder, message, tools, deadline_ms, stopped)

    def run_in(
        self, folder: Path, message: str, tools: Sequence[AgentTool], deadline_ms: int, stopped: Stop
    ) -> AgentResult:
        """A run in this working folder, which ends when `stopped` is set."""
        if stopped.is_set():
            return self._result(ExitStatus.STOPPED)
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
        except (TypeError, ValueError, RecursionError) as error:
            return self._failed("invalid_input", f"The run input is not valid JSON: {error}.")
        try:
            process = subprocess.Popen(
                list(self._command),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                cwd=folder,
                env=_environment(folder),
                start_new_session=os.name == "posix",
            )
        except (OSError, ValueError) as error:
            return self._failed("start_failed", f"The command could not start: {error}.")
        stopped.then(lambda: _terminate(process))
        if stopped.is_set():
            _finish(process, (), ())
            return self._result(ExitStatus.STOPPED)
        out: queue.Queue[tuple[str, str]] = queue.Queue()
        readers = (
            threading.Thread(target=_read_stdout, args=(process.stdout, out), daemon=True),
            threading.Thread(target=_read_stderr, args=(process.stderr,), daemon=True),
        )
        for reader in readers:
            reader.start()
        writers: list[threading.Thread] = []
        try:
            return self._converse(process, request, tools, out, ends_at, writers, stopped)
        finally:
            _finish(process, readers, writers)

    def _converse(
        self,
        process: subprocess.Popen[bytes],
        request: bytes,
        tools: Sequence[AgentTool],
        out: queue.Queue[tuple[str, str]],
        ends_at: float,
        writers: list[threading.Thread],
        stopped: Stop,
    ) -> AgentResult:
        by_name = {tool.name: tool for tool in tools}
        final_seen = False
        final_message: str | None = None
        final_usage: tuple[ModelUsage, ...] | None = None
        stdout_done = False
        stdin_open = True
        exit_code: int | None = None
        delivery_error: str | None = None

        def unfinished(status: ExitStatus) -> AgentResult:
            usage = final_usage if final_seen else _queued_usage(out)
            return self._result(status, usage)

        def exit_failure() -> AgentResult:
            return AgentResult(
                ExitStatus.FAILED,
                self._version,
                None,
                final_usage,
                ErrorInfo("exit_status", f"The command exited with status {exit_code}."),
            )

        def deadline_result() -> AgentResult:
            nonlocal exit_code
            if stopped.is_set():
                return unfinished(ExitStatus.STOPPED)
            if exit_code is None:
                exit_code = process.poll()
            if exit_code is not None and exit_code != 0:
                return exit_failure()
            return unfinished(ExitStatus.TIMED_OUT)

        def observe_exit() -> bool:
            nonlocal exit_code
            if exit_code is None:
                code = process.poll()
                if code is not None:
                    exit_code = code
                    _terminate(process)
            return exit_code is not None

        written = _write_before(process, request, ends_at, stopped, writers)
        if stopped.is_set():
            return unfinished(ExitStatus.STOPPED)
        if written is not True:
            delivery_error = "The command did not accept the run input."
        if not observe_exit() and (written is None or time.monotonic() >= ends_at):
            return deadline_result()
        while True:
            if stopped.is_set():
                return unfinished(ExitStatus.STOPPED)
            if exit_code is not None and stdout_done:
                block = 0.0
            else:
                remaining = ends_at - time.monotonic()
                if remaining <= 0:
                    return deadline_result()
                block = min(POLL_SECONDS, remaining)
            try:
                kind, payload = out.get(timeout=block)
            except queue.Empty:
                kind, payload = "", ""
            if stopped.is_set():
                return unfinished(ExitStatus.STOPPED)
            if kind == "stdout_eof":
                stdout_done = True
            elif kind == "malformed":
                return self._malformed(payload)
            elif kind == "partial":
                if final_seen:
                    return self._malformed("The command wrote data after its final result.")
            elif kind == "line":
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
                    continue
                if event_type == "error":
                    parsed_error = _parse_error(event)
                    if isinstance(parsed_error, str):
                        return self._malformed(parsed_error)
                    return AgentResult(ExitStatus.FAILED, self._version, None, None, parsed_error)
                if event_type == "tool_call":
                    parsed_call = _parse_tool_call(event)
                    if isinstance(parsed_call, str):
                        return self._malformed(parsed_call)
                    call_id, name, arguments = parsed_call
                    if stopped.is_set():
                        return unfinished(ExitStatus.STOPPED)
                    if time.monotonic() >= ends_at:
                        return deadline_result()
                    response = _call_tool_before(
                        by_name, call_id, name, arguments, ends_at, stopped
                    )
                    if stopped.is_set():
                        return unfinished(ExitStatus.STOPPED)
                    if response is None or time.monotonic() >= ends_at:
                        return deadline_result()
                    if exit_code is not None:
                        delivery_error = (
                            delivery_error or "The command exited before it accepted a tool result."
                        )
                        continue
                    written = _write_before(
                        process, _encode(response), ends_at, stopped, writers
                    )
                    if stopped.is_set():
                        return unfinished(ExitStatus.STOPPED)
                    if written is False:
                        delivery_error = delivery_error or "The command did not accept a tool result."
                    elif written is None:
                        if observe_exit():
                            delivery_error = (
                                delivery_error
                                or "The command exited before it accepted a tool result."
                            )
                        elif time.monotonic() >= ends_at:
                            return deadline_result()
                    else:
                        observe_exit()
                    if time.monotonic() >= ends_at:
                        return deadline_result()
                    continue
                return self._malformed(
                    "The command wrote an event that is not tool_call, final or error."
                )
            if exit_code is None:
                observe_exit()
            if exit_code is not None and stdout_done and kind == "":
                if stopped.is_set():
                    return unfinished(ExitStatus.STOPPED)
                if exit_code != 0:
                    return exit_failure()
                if delivery_error is not None:
                    return self._malformed(delivery_error)
                if final_seen:
                    return AgentResult(
                        ExitStatus.COMPLETED, self._version, final_message, final_usage
                    )
                return self._malformed("The command ended without a final result.")

    def _result(
        self, status: ExitStatus, usage: tuple[ModelUsage, ...] | None = None
    ) -> AgentResult:
        return AgentResult(status, self._version, None, usage)

    def _failed(self, code: str, message: str) -> AgentResult:
        return AgentResult(ExitStatus.FAILED, self._version, None, None, ErrorInfo(code, message))

    def _malformed(self, message: str) -> AgentResult:
        return self._failed("malformed_result", message)


@contextmanager
def run_folder() -> Iterator[Path]:
    """A new, empty folder for one run. Neither its name nor the folder around it says anything."""
    with tempfile.TemporaryDirectory(prefix="run-", ignore_cleanup_errors=True) as around:
        folder = Path(around, "work")
        folder.mkdir()
        yield folder


def absolute(part: str) -> str:
    """The run has another working folder than the program that names the file."""
    try:
        return os.path.abspath(part) if os.path.isfile(part) else part
    except ValueError:  # such as a null character. The start of the command reports it
        return part


def _environment(folder: Path) -> dict[str, str]:
    """The usual folder for temporary files is not passed on: records of trials can be there."""
    allowed = {name: os.environ[name] for name in SAFE_ENVIRONMENT if name in os.environ}
    return {**allowed, **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(folder))}


def _encode(payload: object) -> bytes:
    return (json.dumps(payload, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _write_before(
    process: subprocess.Popen[bytes],
    data: bytes,
    ends_at: float,
    stopped: Stop,
    writers: list[threading.Thread],
) -> bool | None:
    if stopped.is_set() or time.monotonic() >= ends_at:
        return None
    stream = process.stdin
    if stream is None:
        return False
    completed = threading.Event()
    failed = False

    def write() -> None:
        nonlocal failed
        try:
            stream.write(data)
            stream.flush()
        except (BrokenPipeError, OSError, ValueError):
            failed = True
        finally:
            completed.set()

    thread = threading.Thread(target=write, daemon=True)
    writers.append(thread)
    thread.start()
    while True:
        remaining = ends_at - time.monotonic()
        if remaining <= 0:
            return None
        if completed.wait(min(remaining, POLL_SECONDS)):
            return not failed
        if stopped.is_set() or process.poll() is not None:
            return None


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
            reader = cast(BufferedReader, stream)
            pending = bytearray()
            while True:
                chunk = reader.read1(65536)
                if not chunk:
                    break
                pending.extend(chunk)
                while True:
                    newline = pending.find(b"\n")
                    if newline < 0:
                        break
                    raw = bytes(pending[: newline + 1])
                    del pending[: newline + 1]
                    if len(raw) > MAX_LINE_BYTES:
                        out.put(("malformed", "The command wrote more than the line limit."))
                        return
                    try:
                        text = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        out.put(("malformed", "The command wrote output that is not UTF-8."))
                        return
                    out.put(("line", text))
                if len(pending) > MAX_LINE_BYTES:
                    out.put(("malformed", "The command wrote more than the line limit."))
                    return
                if pending:
                    out.put(("partial", ""))
            if pending:
                raw = bytes(pending)
                if len(raw) > MAX_LINE_BYTES:
                    out.put(("malformed", "The command wrote more than the line limit."))
                    return
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    out.put(("malformed", "The command wrote output that is not UTF-8."))
                    return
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
    if not line.strip(" \t\r\n"):
        raise ValueError("The command wrote an empty result line.")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out = dict(items)
        if len(out) != len(items):
            raise ValueError("The command wrote a result that repeats a key.")
        return out

    def constant(name: str) -> Any:
        raise ValueError(f"The command wrote the invalid JSON value {name}.")

    try:
        value = json.loads(line, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, RecursionError) as error:
        raise ValueError("The command wrote a result that is not JSON.") from error
    if not isinstance(value, dict):
        raise ValueError("The command wrote a result that is not a JSON object.")
    _validate_json(value)
    return cast(dict[str, Any], value)


def _validate_json(value: Any) -> None:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError as error:
                raise ValueError("The command wrote text that is not valid Unicode.") from error
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("The command wrote a number that is not finite.")
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def _queued_usage(
    out: queue.Queue[tuple[str, str]],
) -> tuple[ModelUsage, ...] | None:
    while True:
        try:
            kind, payload = out.get_nowait()
        except queue.Empty:
            return None
        if kind in ("partial", "stdout_eof"):
            continue
        if kind != "line":
            return None
        try:
            event = _decode(payload)
        except ValueError:
            return None
        event_type = event.get("type")
        if event_type == "final":
            parsed = _parse_final(event)
            if isinstance(parsed, str):
                return None
            return parsed[1]
        if event_type == "tool_call":
            if isinstance(_parse_tool_call(event), str):
                return None
            continue
        return None


def _parse_final(event: Mapping[str, Any]) -> tuple[str, tuple[ModelUsage, ...] | None] | str:
    message = event.get("message")
    if not isinstance(message, str):
        return "The final result must have a string message."
    if not re.search(NOT_BLANK, message):
        return "The final result must have a non-empty message."
    try:
        message.encode("utf-8")
    except UnicodeEncodeError:
        return "The final result must have valid Unicode text."
    try:
        usage = _parse_usage(event.get("usage"))
    except ValueError as error:
        return f"The final result has invalid usage: {error}."
    return message, usage


def _parse_error(event: Mapping[str, Any]) -> ErrorInfo | str:
    code = event.get("code")
    message = event.get("message")
    if not isinstance(code, str) or not re.search(NOT_BLANK, code):
        return "An error event needs a non-empty string code."
    if not isinstance(message, str) or not re.search(NOT_BLANK, message):
        return "An error event needs a non-empty string message."
    return ErrorInfo(code, message)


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
    stopped: Stop,
) -> dict[str, Any] | None:
    completed = threading.Event()
    results: list[dict[str, Any]] = []
    context = contextvars.copy_context()

    def call() -> None:
        try:
            results.append(context.run(_call_tool, by_name, call_id, name, arguments))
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
    response = {"type": "tool_result", "id": call_id, "ok": True, "result": result}
    try:
        _encode(response)
    except (TypeError, ValueError, RecursionError) as error:
        return {
            "type": "tool_result",
            "id": call_id,
            "ok": False,
            "error": {"type": type(error).__name__, "message": str(error)},
        }
    return response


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


def _finish(
    process: subprocess.Popen[bytes],
    readers: Sequence[threading.Thread],
    writers: Sequence[threading.Thread] = (),
) -> None:
    _terminate(process)
    for writer in writers:
        writer.join(timeout=1)
    _close_stdin(process)
    for reader in readers:
        reader.join(timeout=1)
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            try:
                stream.close()
            except (OSError, ValueError):
                pass
