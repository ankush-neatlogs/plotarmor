"""PlotArmor between an MCP client and an MCP server, without a change to either. docs/mcp.md shows how.

    python -m plotarmor.adapters.mcp --config plotarmor-mcp.json --task-id ticket-1 -- my-server --its-options

The client starts this command in place of its server. Both sides speak MCP over stdio. Every message
goes through byte for byte. Only `tools/call` takes the way of every tool: recorder, Shield, server. So
it works with each revision of the protocol, and needs no SDK.

What a tool does is declared by its owner. One that nobody declared goes through too, because the
agent needs it, but it is recorded and reported as not protected.
"""

from __future__ import annotations

import argparse
import contextvars
import hashlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from plotarmor.contract import ContractError, loads
from plotarmor.interfaces import ToolError, ToolTimeout, WriteRefused
from plotarmor.runtime import Armor, Run
from plotarmor.schema import Idempotency, Mode, ToolDef

logger = logging.getLogger("plotarmor.mcp")

TASK_KEY = "plotarmor/task_id"  # in the `_meta` of a call: the piece of work that it belongs to
READ_TIMEOUT_MS = 10_000
FINISH_SECONDS = 1.0  # for calls that are under way when the client closes the connection
EXIT_SECONDS = 5.0  # for the server after that. A client usually waits 2 seconds and then kills both

_PROTOCOL = "io.modelcontextprotocol/"
_CONTENT, _STRUCTURED = "mcp_content", "mcp_structured"
_NOT_SENT = "not_sent"
# A list tool that says one of these has not returned everything.
_MORE = ("nextCursor", "next_cursor", "next_page", "nextPageToken", "next_page_token", "hasMore", "has_more")
_READ_BACK = {"tool", "arguments", "items", "fields", "timeout_ms"}


class ConfigError(ValueError):
    """The configuration cannot be used. The message says what to change."""


# --- What travels ------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Question:
    """A request to the server that somebody here waits for."""

    done: threading.Event = field(default_factory=threading.Event)
    line: bytes | None = None  # the answer as it came
    message: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class _Call:
    """One `tools/call` of the client."""

    id: str | int
    name: str
    line: bytes
    sent: bool = False
    cancelled: bool = False
    answer: bytes | None = None


class _Lost(ToolError):
    """The connection ended before the answer came."""

    def __init__(self, message: str) -> None:
        super().__init__("connection_lost", message)


_call: ContextVar[_Call] = ContextVar("plotarmor_mcp_call")


def _key(id: Any) -> str:
    return json.dumps(id)  # 1 and "1" are two ids


def _line(message: Any) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode() + b"\n"


def _response(id: Any, result: dict[str, Any]) -> bytes:
    return _line({"jsonrpc": "2.0", "id": id, "result": result})


def _error(id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": f"PlotArmor: {message}"}}


def _said(text: str) -> dict[str, Any]:
    """An error that the model reads, so that it knows what to do next."""
    return {"resultType": "complete", "content": [{"type": "text", "text": text}], "isError": True}


# --- What a result means -----------------------------------------------------------------------------


def value_of(result: Any, *, whole: bool = True) -> Any:
    """What the tool returned, as a function would: its structured content, or else its JSON or text.

    With `whole`, content that says it in other words than plain JSON is kept too, so that a repeat gets
    all of the first answer. Raises ToolError if this is no answer of the tool.
    """
    if not isinstance(result, dict):
        raise ToolError("no_result", "the server sent no result")
    kind = result.get("resultType", "complete")
    if kind != "complete":  # such as input_required: the server has not finished, and nobody knows what it did
        raise ToolError(str(kind), f"the server did not finish the call: {kind}")
    content = result.get("content")
    if not isinstance(content, list) and "structuredContent" not in result:
        raise ToolError("no_result", "the server sent something else than the result of a tool")
    content = content if isinstance(content, list) else []
    text = _only_text(content)
    parsed = _json(text)
    if result.get("isError"):
        said = result.get("structuredContent", parsed)
        code = said.get("code") if isinstance(said, dict) else None
        raise ToolError(code if isinstance(code, str) and code.strip() else "tool_error", text or "the tool failed")
    if "structuredContent" not in result:
        if isinstance(parsed, dict):
            return parsed
        return {_CONTENT: content} if text is None else text
    structured = result["structuredContent"]
    if not isinstance(structured, dict):
        return {_CONTENT: content, _STRUCTURED: structured}
    return structured if not whole or not content or parsed == structured else {**structured, _CONTENT: content}


def result_of(value: Any) -> dict[str, Any]:
    """The other way: the answer to a repeat, from what is stored or was read back."""
    out: dict[str, Any] = {"resultType": "complete"}
    if isinstance(value, dict):
        rest = dict(value)
        content = rest.pop(_CONTENT, None)
        if _STRUCTURED in rest:
            out["structuredContent"] = rest[_STRUCTURED]
        elif rest or content is None:
            out["structuredContent"] = rest
        if content is not None:
            return {**out, "content": content}
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return {**out, "content": [{"type": "text", "text": text}]}


def _only_text(content: list[Any]) -> str | None:
    if len(content) != 1 or not isinstance(content[0], dict) or content[0].get("type") != "text":
        return None
    text = content[0].get("text")
    return text if isinstance(text, str) else None


def _json(text: str | None) -> Any:
    try:
        return None if text is None else loads(text)
    except ContractError:
        return None


# --- The proxy ---------------------------------------------------------------------------------------


class Proxy:
    """One client on `client_in` and `client_out`, and one server that `command` starts.

    `tools` says what each tool does, by its name at the server. The settings are those of `armor.tool`.
    `read_back` is a function as there, or names a tool of the same server that lists the effects:
    `{"tool": "list_refunds", "items": "refunds"}`.

    `task_id` names the piece of work for all calls. A client that serves several gives each call its own
    in `_meta`, under `plotarmor/task_id`.
    """

    def __init__(
        self,
        armor: Armor,
        command: Sequence[str],
        tools: Mapping[str, Mapping[str, Any]],
        *,
        task_id: str | None = None,
        client_in: int = 0,
        client_out: int = 1,
    ) -> None:
        if isinstance(command, str) or not command:
            raise ConfigError("name the command that starts the MCP server, after --")
        self._armor, self._command, self._task_id = armor, list(command), task_id
        self._in, self._out = client_in, client_out
        self._declared = {name: dict(settings) for name, settings in tools.items()}
        self._lock = threading.Lock()  # the tables below
        self._sending = threading.Lock()  # what goes to the server, and whether a call has gone
        self._answering = threading.Lock()  # what goes to the client
        self._waiting: dict[str, _Question] = {}
        self._given_up: set[str] = set()  # nobody waits for these answers any more
        self._calls: dict[str, _Call] = {}
        self._workers: set[threading.Thread] = set()
        self._lists: dict[str, bool] = {}  # requests for the list of tools, and whether for its first page
        self._runs: dict[str | None, Run] = {}
        self._tools: dict[str, tuple[Callable[..., Any], ToolDef]] = {}
        self._told: set[str] = set()
        self._meta: dict[str, Any] = {}
        self._server_ended = False
        self._server: subprocess.Popen[bytes] | None = None
        for name in self._declared:
            self._tool(name)  # a mistake in the declaration is told now, and not at the first refund

    def run(self) -> int:
        """Serve until one side closes. Returns the exit status of the server."""
        self._server = server = subprocess.Popen(self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        answers = threading.Thread(target=self._read_server, daemon=True)
        answers.start()
        threading.Thread(target=self._read_client, daemon=True).start()
        try:
            status = server.wait()
            answers.join(FINISH_SECONDS)  # what the server said last
            self._lose_all()
            self._finish_calls(FINISH_SECONDS)
            return status if status >= 0 else 128 - status
        finally:
            if server.poll() is None:  # such as after a SIGTERM
                self._stop_server()
                self._lose_all()
                self._finish_calls(FINISH_SECONDS)
            with self._lock:
                runs = list(self._runs.values())
            for run in runs:
                run.end()

    # --- From the client ---------------------------------------------------------------------------

    def _read_client(self) -> None:
        for line in _lines(self._in):
            try:
                self._from_client(line)
            except Exception:  # the next message must still be read
                logger.exception("A message of the client was not handled.")
        self._finish_calls(FINISH_SECONDS)
        self._stop_server(EXIT_SECONDS)

    def _from_client(self, line: bytes) -> None:
        if not line.strip():
            return
        try:
            message = loads(line)
        except ContractError as exc:
            # Not passed on: a server that reads it differently could find a write in it.
            self._to_client(_line(_error(None, -32700, f"the message is {exc.message}. It was not sent on")))
            return
        if isinstance(message, list):
            self._batch(line, message)
        elif not isinstance(message, dict):
            self._to_client(_line(_error(None, -32600, "a message must be an object")))
        elif message.get("method") == "tools/call":
            self._start_call(line, message)
        else:
            self._pass_on(line, message)

    def _batch(self, line: bytes, messages: list[Any]) -> None:
        """Only revision 2025-03-26 has these."""
        items = [item for item in messages if isinstance(item, dict)]
        if not any(item.get("method") == "tools/call" for item in items):
            self._to_server(line)
            return
        text = "a batch with a tools/call is not supported. Nothing of it was sent on. Send each message alone"
        self._to_client(_line([_error(item["id"], -32600, text) for item in items if "method" in item and "id" in item]))

    def _pass_on(self, line: bytes, message: dict[str, Any]) -> None:
        method, params = message.get("method"), message.get("params")
        params = params if isinstance(params, dict) else {}
        self._remember_protocol(params)
        if method == "tools/list" and "id" in message:
            with self._lock:
                self._lists[_key(message["id"])] = params.get("cursor") is None
        if method == "notifications/cancelled":
            with self._lock:
                call = self._calls.get(_key(params.get("requestId")))
            if call is not None:
                with self._sending:
                    call.cancelled = True
                    if not call.sent:
                        return  # the server does not know this call, and will not get it now
        self._to_server(line)

    def _remember_protocol(self, params: Mapping[str, Any]) -> None:
        """Since 2026-07-28 each request says which protocol it speaks. Our own must say the same."""
        meta = params.get("_meta")
        if isinstance(meta, dict) and f"{_PROTOCOL}protocolVersion" in meta:
            names = ("protocolVersion", "clientCapabilities", "clientInfo")
            self._meta = {key: meta[key] for name in names if (key := _PROTOCOL + name) in meta}

    def _start_call(self, line: bytes, message: dict[str, Any]) -> None:
        id, params = message.get("id"), message.get("params")
        if isinstance(id, bool) or not isinstance(id, (str, int)):
            self._tell("no id", "A tools/call without an id was not sent on: nobody could be told how it ended.")
            return
        name = params.get("name") if isinstance(params, dict) else None
        arguments = params.get("arguments") if isinstance(params, dict) else None
        arguments = {} if arguments is None else arguments
        if not isinstance(name, str) or not name or not isinstance(arguments, dict):
            self._to_client(_line(_error(id, -32602, "tools/call needs the name of a tool and its arguments")))
            return
        assert isinstance(params, dict)
        self._remember_protocol(params)
        call = _Call(id, name, line)
        worker = threading.Thread(target=self._work, args=(call, arguments, self._task(params)), daemon=True)
        with self._lock:
            taken = self._calls.setdefault(_key(id), call) is not call
            if not taken:
                self._workers.add(worker)
        if taken:
            self._to_client(_line(_error(id, -32600, f"the id {id} belongs to a call that is still running")))
            return
        worker.start()

    def _task(self, params: Mapping[str, Any]) -> str | None:
        meta = params.get("_meta")
        given = meta.get(TASK_KEY) if isinstance(meta, dict) else None
        return given if isinstance(given, str) and given.strip() else self._task_id

    # --- One call ------------------------------------------------------------------------------------

    def _work(self, call: _Call, arguments: dict[str, Any], task_id: str | None) -> None:
        try:
            answer = self._answer(call, arguments, task_id)
        except Exception as exc:
            logger.exception("A call to %s failed in PlotArmor.", call.name)
            answer = call.answer or _line(_error(call.id, -32603, f"internal error {type(exc).__name__}"))
        # The id is free again before the client can see the answer and use it.
        with self._lock:
            self._calls.pop(_key(call.id), None)
        if not call.cancelled:
            self._to_client(answer)
        with self._lock:
            self._workers.discard(threading.current_thread())

    def _answer(self, call: _Call, arguments: dict[str, Any], task_id: str | None) -> bytes:
        name = call.name
        function, definition = self._tool(name)
        self._report(name, definition, task_id)
        lacks = [field for field in definition.identity_fields if arguments.get(field) is None]
        if lacks:
            self._tell(
                f"identity {name}",
                f"{name} was called without {', '.join(lacks)}, which identifies the write, so that call was NOT protected.",
            )
        run = self._run_for(task_id)
        _call.set(call)
        try:
            value = run.bind(function)(**arguments)
        except WriteRefused as exc:
            return call.answer or _response(call.id, _said(str(exc)))
        except (ToolTimeout, _Lost) as exc:
            return call.answer or _response(call.id, _said(f"{exc} {_next_step(definition, run.context.mode)}"))
        except ToolError:  # the server's own error, or a call that was cancelled before it was sent
            return call.answer or _line(_error(call.id, -32603, f"{name} was not called"))
        # What the server said goes on as it came. Without it, this is a repeat of an earlier call.
        return call.answer or _response(call.id, result_of(value))

    def _forward(self, /, **arguments: Any) -> Any:
        """The tool, as the recorder and the Shield see it. It sends what the client sent."""
        call = _call.get()
        definition, question = self._tool(call.name)[1], _Question()
        with self._sending:
            if call.cancelled:
                raise ToolError(_NOT_SENT, "The client cancelled the call before it was sent.")
            call.sent = True
            self._ask(_key(call.id), question, call.line)
        self._wait(_key(call.id), question, definition.timeout_ms, call.name)
        call.answer = question.line
        error = question.message.get("error")
        if error is not None:
            code = error.get("code") if isinstance(error, dict) else None
            raise ToolError(str(code), str(error.get("message") if isinstance(error, dict) else error))
        # An output_schema of the owner describes what the tool returns, and not what we add to it.
        return value_of(question.message.get("result"), whole=definition.output_schema is None)

    def _run_for(self, task_id: str | None) -> Run:
        with self._lock:
            run = self._runs.get(task_id)
            if run is None:
                # In a context of its own, or the second task would become a sub-agent of the first.
                run = contextvars.Context().run(lambda: self._armor.run(task_id=task_id).start())
                self._runs[task_id] = run
            return run

    # --- To the server and back ------------------------------------------------------------------------

    def _ask(self, key: str, question: _Question, line: bytes) -> None:
        """The caller holds `_sending`."""
        with self._lock:
            if self._server_ended:
                raise _Lost("The MCP server has ended, and this call did not reach it.")
            self._given_up.discard(key)
            self._waiting[key] = question
        try:
            assert self._server is not None and self._server.stdin is not None
            self._server.stdin.write(line)
            self._server.stdin.flush()
        except (OSError, ValueError) as exc:
            with self._lock:
                self._waiting.pop(key, None)
            raise _Lost("The connection to the MCP server broke while the call was sent.") from exc

    def _wait(self, key: str, question: _Question, timeout_ms: int | None, name: str) -> None:
        if not question.done.wait(None if timeout_ms is None else timeout_ms / 1000):
            with self._lock:
                late = self._waiting.pop(key, None) is not None  # it can come just now
                if late:
                    self._given_up.add(key)
            if late:
                reason = {"requestId": json.loads(key), "reason": "no answer in time"}
                self._to_server(_line({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": reason}))
                raise ToolTimeout(f"{name} did not answer within {timeout_ms} ms.")
            question.done.wait()
        if question.line is None:
            raise _Lost(f"The MCP server ended before {name} answered.")

    def _to_server(self, line: bytes) -> None:
        server = self._server
        assert server is not None and server.stdin is not None
        with self._sending:
            try:
                server.stdin.write(line if line.endswith(b"\n") else line + b"\n")
                server.stdin.flush()
            except (OSError, ValueError):
                pass  # it has ended, and the client is about to see that

    def _read_server(self) -> None:
        assert self._server is not None and self._server.stdout is not None
        for line in _lines(self._server.stdout.fileno()):
            try:
                self._from_server(line)
            except Exception:
                logger.exception("A message of the server was not handled.")
        self._lose_all()

    def _from_server(self, line: bytes) -> None:
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            self._to_client(line)
            return
        if isinstance(message, list):
            kept = [item for item in message if not self._take(_line(item), item)]
            if len(kept) == len(message):
                self._to_client(line)
            elif kept:
                self._to_client(_line(kept))
        elif not self._take(line, message):
            self._to_client(line)

    def _take(self, line: bytes, message: Any) -> bool:
        """Whether this is an answer that somebody here waits for, or has waited for."""
        if not isinstance(message, dict) or "method" in message or "id" not in message:
            return False
        key = _key(message["id"])
        with self._lock:
            question = self._waiting.pop(key, None)
            given_up = key in self._given_up
            self._given_up.discard(key)
            first_page = self._lists.pop(key, None)
        if question is not None:
            question.line, question.message = line, message
            question.done.set()
            return True
        if first_page is not None:
            self._look_at_list(message.get("result"), first_page)
        return given_up

    def _lose_all(self) -> None:
        with self._lock:
            self._server_ended = True
            lost, self._waiting = list(self._waiting.values()), {}
        for question in lost:
            question.done.set()

    def _finish_calls(self, seconds: float) -> None:
        with self._lock:
            workers = list(self._workers)
        ends_at = time.monotonic() + seconds
        for worker in workers:
            if worker.ident is not None:
                worker.join(max(0.0, ends_at - time.monotonic()))

    def _stop_server(self, patience: float = 0.0) -> None:
        server = self._server
        assert server is not None and server.stdin is not None
        with self._sending:
            try:
                server.stdin.close()
            except OSError:
                pass
        for end, seconds in ((None, patience), (server.terminate, FINISH_SECONDS), (server.kill, FINISH_SECONDS)):
            if end is not None:
                end()
            try:
                server.wait(seconds)
                return
            except subprocess.TimeoutExpired:
                continue

    def _to_client(self, line: bytes) -> None:
        line = line if line.endswith(b"\n") else line + b"\n"
        with self._answering:
            try:
                while line:
                    line = line[os.write(self._out, line) :]
            except OSError:
                pass  # the client has gone. What was done is stored, and the next one will be told

    # --- What the owner declared ---------------------------------------------------------------------------

    def _tool(self, name: str) -> tuple[Callable[..., Any], ToolDef]:
        with self._lock:
            known = self._tools.get(name)
            if known is None:
                known = self._tools[name] = self._wrap(name, self._declared.get(name))
            return known

    def _wrap(self, name: str, declared: Mapping[str, Any] | None) -> tuple[Callable[..., Any], ToolDef]:
        settings = dict(declared or {})
        read_back = settings.get("read_back")
        if isinstance(read_back, Mapping):
            settings["read_back"] = self._reader(name, read_back, settings.get("effect_id_field"))
        fields = [_names(settings.get(setting)) for setting in ("identity_fields", "content_fields", "key_argument")]
        # The server's own schema can change from one day to the next. The names that the owner relies on do not.
        properties: dict[str, Any] = {field: {} for names in fields for field in names}
        settings.setdefault("input_schema", {"type": "object", "properties": properties})
        # Here PlotArmor itself knows that nothing was sent.
        settings["errors"] = {**settings.get("errors", {}), _NOT_SENT: "no_effect"}
        for setting, value in settings.items():
            if isinstance(value, list):
                settings[setting] = tuple(value)
        recorded = record_name(name)
        try:
            function = self._armor.tool(self._forward, **{**settings, "name": recorded})
        except (TypeError, ValueError) as exc:  # a ContractError is a ValueError
            raise ConfigError(f"tools.{name}: {exc}") from exc
        return function, self._armor.tools[recorded].definition

    def _reader(self, name: str, how: Mapping[str, Any], effect_id_field: Any) -> Callable[..., list[Any]]:
        unknown = how.keys() - _READ_BACK
        if unknown or not isinstance(how.get("tool"), str):
            raise ConfigError(
                f"tools.{name}.read_back needs the name of a tool of the server that lists the effects, such as "
                f'{{"tool": "list_refunds", "items": "refunds"}}. It can have {", ".join(sorted(_READ_BACK))}'
            )
        if not effect_id_field:
            raise ConfigError(f"tools.{name}: read_back needs effect_id_field, the field with the id of a record")
        tool, items, renamed = how["tool"], how.get("items"), dict(how.get("fields", {}))
        given = how.get("arguments")

        def read_back(identity: Mapping[str, Any]) -> list[Any]:
            named = dict(identity) if given is None else {theirs: identity[ours] for theirs, ours in given.items()}
            answer = self._read(tool, named, how.get("timeout_ms", READ_TIMEOUT_MS))
            if isinstance(answer, dict):
                more = [field for field in _MORE if answer.get(field)]
                if more:
                    raise ValueError(f"{tool} returned only a part of the list: it has {more[0]}")
            records = answer if items is None else answer.get(items) if isinstance(answer, dict) else None
            if isinstance(records, dict) and _STRUCTURED in records:
                records = records[_STRUCTURED]
            if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
                raise ValueError(f"{tool} returned no list of records{'' if items is None else f' in {items!r}'}")
            theirs = {theirs: ours for ours, theirs in renamed.items()}
            return [{theirs.get(key, key): value for key, value in record.items()} for record in records]

        return read_back

    def _read(self, tool: str, arguments: dict[str, Any], timeout_ms: int) -> Any:
        """Call a tool of the server for PlotArmor itself. The client sees nothing of it."""
        id = f"plotarmor-{uuid.uuid4().hex}"
        params: dict[str, Any] = {"name": tool, "arguments": arguments}
        if self._meta:
            params["_meta"] = self._meta
        question = _Question()
        line = _line({"jsonrpc": "2.0", "id": id, "method": "tools/call", "params": params})
        with self._sending:
            self._ask(_key(id), question, line)
        self._wait(_key(id), question, timeout_ms, tool)
        if "error" in question.message:
            raise ToolError("read_failed", f"{tool} failed")
        result = question.message.get("result")
        value = value_of(result, whole=False)
        parsed = _json(value) if isinstance(value, str) else None  # a list as text
        return value if parsed is None else parsed

    # --- What a person must know ------------------------------------------------------------------------------

    def _look_at_list(self, result: Any, first_page: bool) -> None:
        """The list goes to the client as it is. It says before the first call which tools are not safe."""
        listed = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(listed, list):
            return
        names = set()
        for item in listed:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            name = item["name"]
            names.add(name)
            try:
                definition = self._tool(name)[1]
            except ConfigError as exc:
                self._tell(f"tool {name}", str(exc))
                continue
            self._report(name, definition, "", item.get("annotations"))
            schema = item.get("inputSchema")
            known = schema.get("properties") if isinstance(schema, dict) else None
            wanted = (*definition.identity_fields, *definition.content_fields)
            lacks = [field for field in wanted if isinstance(known, dict) and field not in known]
            if lacks:
                self._tell(
                    f"fields {name}",
                    f"{name} has no argument {', '.join(lacks)}, but its declaration names it. Without its "
                    f"identity a call is NOT protected. Its arguments are: {', '.join(known or ()) or 'none'}.",
                )
        if first_page and not (isinstance(result, dict) and "nextCursor" in result):
            for name in self._declared.keys() - names:
                self._tell(f"missing {name}", f"{name} is declared, but the server has no such tool.")

    def _report(self, name: str, tool: ToolDef, task_id: str | None, hints: Any = None) -> None:
        if not tool.writes or tool.idempotency is Idempotency.NATURAL:
            return
        if not tool.protected:
            why = "is not declared" if name not in self._declared else "is declared without identity_fields"
            hinted = [hint for hint in ("readOnlyHint", "idempotentHint") if isinstance(hints, dict) and hints.get(hint)]
            says = f" The server says {' and '.join(hinted)}, but that is a hint and no proof." if hinted else ""
            self._tell(
                f"tool {name}",
                f"{name} {why}, so it is NOT protected: it goes through, and a repeated call can do it twice."
                f"{says} Say in the configuration what it does.",
            )
        elif task_id is None:
            self._tell(
                "task",
                "There is no task id, so a repeated write is recognized only until this process ends, and two "
                "tasks in it are taken for one. Give --task-id, or send plotarmor/task_id in the _meta of each call.",
            )

    def _tell(self, topic: str, text: str) -> None:
        with self._lock:
            if topic in self._told:
                return
            self._told.add(topic)
        logger.warning("%s", text)


def record_name(name: str) -> str:
    """MCP allows more in a name than a record does, such as a dot. Two tools never get one name."""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name):
        return name
    plain = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:100]
    return f"{plain}-{hashlib.sha256(name.encode('utf-8', 'replace')).hexdigest()[:12]}"


def _next_step(tool: ToolDef, mode: Mode) -> str:
    """What the agent may do after an answer was lost."""
    if not tool.writes:
        return "It only reads, so it can be called again."
    if tool.idempotency is Idempotency.NATURAL:
        return "A repeat has no second effect, so it can be called again."
    if tool.protected and mode is Mode.GUARD:
        return (
            "Nobody knows yet whether it was done. Call it again with the same values: PlotArmor then looks "
            "before anything is sent, and nothing is done twice."
        )
    return "It may have been done. Check that before you call it again: a repeat can do it twice."


def _names(value: Any) -> tuple[str, ...]:
    return () if value is None else (value,) if isinstance(value, str) else tuple(value)


def _lines(source: int) -> Iterator[bytes]:
    """With the end of each line. It reads the descriptor itself: a thread that waits in a buffered
    reader holds its lock, and Python then cannot end."""
    rest = b""
    while True:
        try:
            chunk = os.read(source, 65536)
        except OSError:
            chunk = b""
        if not chunk:
            break
        *lines, rest = (rest + chunk).split(b"\n")
        for line in lines:
            yield line + b"\n"
    if rest:
        yield rest


# --- The command ---------------------------------------------------------------------------------------------

_SETTINGS = {"agent", "agent_version", "organization", "project", "mode", "folder", "tools"}
_DECLARED = {
    "version", "output_schema", "side_effect", "timeout_ms", "permissions", "identity_fields", "content_fields",
    "idempotency", "key_argument", "effect_id_field", "status", "read_back", "settle_ms", "errors", "on_shield_failure", "redact",
}  # fmt: skip


def configure(file: str | os.PathLike[str]) -> tuple[Armor, dict[str, dict[str, Any]]]:
    """Read the configuration. docs/mcp.md has every setting."""
    path = Path(file)
    try:
        given = loads(path.read_bytes())
    except OSError as exc:
        raise ConfigError(f"{path}: {exc.strerror or exc}") from exc
    except ContractError as exc:
        raise ConfigError(f"{path}: {exc.message}") from exc
    if not isinstance(given, dict) or not isinstance(given.get("tools"), dict):
        raise ConfigError(f'{path}: needs "tools", an object that says what each tool does')
    if unknown := given.keys() - _SETTINGS:
        raise ConfigError(f"{path}: there is no setting {', '.join(sorted(unknown))}. It can have {_or(_SETTINGS)}")
    for name, declared in given["tools"].items():
        if not isinstance(declared, dict):
            raise ConfigError(f"{path}: tools.{name} must be an object")
        if unknown := declared.keys() - _DECLARED:
            raise ConfigError(
                f"{path}: tools.{name} has no setting {', '.join(sorted(unknown))}. It can have {_or(_DECLARED)}"
            )
        if "side_effect" not in declared:
            raise ConfigError(f"{path}: tools.{name} needs side_effect: read, write, destructive or irreversible")
    # Beside the file: a client starts its servers in a folder that nobody knows.
    folder = path.resolve().parent / given.get("folder", ".plotarmor")
    folder.mkdir(parents=True, exist_ok=True)
    try:
        armor = Armor(
            given.get("agent", "mcp-client"),
            given.get("agent_version", "undeclared"),
            events=folder / "events.db",
            actions=folder / "claims.db",
            organization=given.get("organization", "local"),
            project=given.get("project", "default"),
            mode=given.get("mode", "guard"),
        )
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    return armor, given["tools"]


def _or(names: set[str]) -> str:
    return ", ".join(sorted(names))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m plotarmor.adapters.mcp",
        description="Put PlotArmor between an MCP client and an MCP server that speak over stdio.",
        epilog="It ends with the exit status of the server, or 2 if the configuration cannot be used.",
    )
    parser.add_argument("--config", required=True, metavar="FILE", help="what each tool does, in JSON; see docs/mcp.md")
    parser.add_argument("--task-id", metavar="ID", help="the piece of work, such as a ticket: use it again after a restart")
    parser.add_argument("command", nargs="+", metavar="COMMAND", help="the MCP server and its arguments, after --")
    args = parser.parse_args(argv)
    # stdout belongs to the protocol. The client shows or keeps what is on stderr.
    logging.basicConfig(stream=sys.stderr, format="plotarmor: %(message)s")
    # The runtime tells how to declare a tool in Python. Here it is done in the configuration.
    logging.getLogger("plotarmor").addFilter(lambda record: "armor.tool(" not in record.getMessage())
    try:
        armor, tools = configure(args.config)
        proxy = Proxy(armor, args.command, tools, task_id=args.task_id)
    except ConfigError as exc:
        print(f"plotarmor: {exc}", file=sys.stderr)
        return 2

    def end(number: int, _: Any) -> None:
        raise SystemExit(128 + number)

    signal.signal(signal.SIGTERM, end)
    try:
        return proxy.run()
    except OSError as exc:
        print(f"plotarmor: {args.command[0]} could not start: {exc.strerror or exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
