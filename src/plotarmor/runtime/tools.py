"""What PlotArmor knows about a function: its input schema and the names of its arguments."""

from __future__ import annotations

import enum
import functools
import inspect
import logging
import sqlite3
import traceback
import types
import typing
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from typing import Any, Literal, TypedDict, Union, get_args, get_origin

from plotarmor.interfaces import FoundEffect, Tool
from plotarmor.schema import (
    Batch,
    ContractError,
    ErrorMeaning,
    Idempotency,
    Job,
    OnFailure,
    Pagination,
    ReadBack,
    SideEffectKind,
    ToolDef,
    Total,
)

logger = logging.getLogger("plotarmor")
# Set while a read_back is only tried and will be called again if it fails, so a failure is no news yet.
trying: ContextVar[bool] = ContextVar("plotarmor_trying", default=False)

_JSON_TYPES = {
    str: "string", int: "integer", float: "number", bool: "boolean",
    dict: "object", list: "array", tuple: "array", type(None): "null",
}  # fmt: skip


class Declared(TypedDict, total=False):
    """What the owner can say about a tool. ToolDef explains each field.

    `read_back` is a function that gets the identity fields and their values, such as
    `{"order_id": "order-1"}`, and returns all records in the target system that have them. It
    returns each one as the tool does, with the names of the arguments and the `effect_id_field`, or
    as a FoundEffect if the tool answers in another form. `settle_ms` is how long after a write it may
    still miss it. One field name may be given as plain text.

    `total` with `read_total` is for a system that lists no records, only a number such as a balance.
    `read_total` gets the identity fields too, and returns a FoundTotal.

    `job` is for a tool that only starts a job. `job_status` gets the id of a job as text, and returns
    "running", "succeeded", "failed" or "unknown", or a JobStatus.
    """

    name: str
    version: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    side_effect: SideEffectKind | Literal["read", "write", "destructive", "irreversible", "unknown"]
    timeout_ms: int | None
    permissions: tuple[str, ...] | str
    identity_fields: tuple[str, ...] | str
    content_fields: tuple[str, ...] | str
    idempotency: Idempotency | Literal["none", "key", "natural", "unknown"]
    key_argument: str | None
    effect_id_field: str | None
    read_back: Callable[[Mapping[str, Any]], Any] | None
    settle_ms: int
    total: Total | None
    read_total: Callable[[Mapping[str, Any]], Any] | None
    job: Job | None
    job_status: Callable[[str], Any] | None
    errors: Mapping[str, ErrorMeaning | Literal["no_effect", "unknown"]]
    on_shield_failure: OnFailure | Literal["refuse", "allow"]
    pagination: Pagination | None
    redact: tuple[str, ...] | str
    not_applicable: Mapping[str, str]
    batch: Batch | Mapping[str, Any] | None


def describe(function: Callable[..., Any], declared: Declared) -> Tool:
    """Make a Tool of a function. What nobody declared is `unknown`, never a guess."""
    given: dict[str, Any] = dict(declared)
    unknown = given.keys() - Declared.__annotations__.keys()
    if unknown:
        known = ", ".join(Declared.__annotations__)
        raise TypeError(f"a tool has no setting {', '.join(sorted(unknown))}. It has: {known}")
    name = given.pop("name", None) or _name(function)
    read_back = given.pop("read_back", None)
    settle_ms = given.pop("settle_ms", None)
    read_total, job_status = given.pop("read_total", None), given.pop("job_status", None)
    if settle_ms is not None and read_back is None:
        raise ValueError(f"{name}: settle_ms needs read_back")
    if given.get("key_argument") is not None:
        given.setdefault("idempotency", Idempotency.KEY)
    given.setdefault("version", "undeclared")
    given.setdefault("side_effect", SideEffectKind.UNKNOWN)
    given.setdefault("input_schema", input_schema(function))
    for mapping in ("errors", "not_applicable"):
        if mapping in given:
            given[mapping] = dict(given[mapping])
    if "batch" in given and isinstance(given["batch"], Mapping):
        given["batch"] = Batch(**given["batch"])
    for names in ("identity_fields", "content_fields", "redact", "permissions"):
        if isinstance(given.get(names), str):
            given[names] = (given[names],)
    if (given.get("identity_fields") or given.get("batch")) and given.get("timeout_ms") is None:
        raise ValueError(
            f"{name}: identity_fields or batch needs timeout_ms in the same place: the longest time in milliseconds "
            "that one call can still be writing, such as timeout_ms=30_000. After it, a lost write can no "
            "longer happen"
        )
    arguments = given["input_schema"].get("properties", {}) if isinstance(given["input_schema"], dict) else {}
    if given.get("batch") is None:
        for setting in ("identity_fields", "content_fields", "key_argument"):
            value = given.get(setting) or ()
            for field in (value,) if isinstance(value, str) else value:
                if field not in arguments:
                    raise ValueError(
                        f"{name}: {setting} names {field!r}, which is not an argument of {name}. "
                        f"Its arguments are: {', '.join(arguments) or 'none that PlotArmor can see'}"
                    )
    try:
        definition = ToolDef(name=name, read_back=ReadBack(settle_ms or 0) if read_back else None, **given)
    except ContractError as exc:
        raise ContractError(f"{name}: {exc.path.removeprefix('ToolDef.')}", exc.message) from None
    finder = None if read_back is None else _finder(definition, function, read_back)
    return Tool(definition, function, finder, read_total=read_total, job_status=job_status)


def advice(tool: Tool) -> str | None:
    """What guard mode lacks to protect this tool or to prove something about it, and the line of code
    that changes it."""
    definition = tool.definition
    if definition.idempotency is Idempotency.NATURAL:
        return None
    unknown = definition.side_effect is SideEffectKind.UNKNOWN
    if definition.side_effect is SideEffectKind.READ or (definition.protected and not unknown):
        return None
    if definition.protected:
        return (
            f"{definition.name}: say that it writes. Its identity_fields are enough to protect it, but without "
            f'side_effect nothing about it can be proven, so no run gets a PASS. Add where you wrap it:\n'
            f'    armor.tool(side_effect="write", ...)'
        )
    names = list(definition.input_schema.get("properties", {}))
    key = next((name for name in names if name.endswith("_id")), names[0] if names else "order_id")
    writes = f'side_effect="write", identity_fields="{key}", timeout_ms=30_000'
    if unknown:
        return (
            f"{definition.name} is not protected: PlotArmor does not know if it writes. Say it where you "
            f'wrap it:\n    it only reads:  armor.tool(side_effect="read", timeout_ms=5_000)\n'
            f"    it writes:      armor.tool({writes})\n    {_IDENTITY}"
        )
    return (
        f"{definition.name} is not protected: nothing says which calls are the same write. "
        f"Wrap it with:\n    armor.tool({writes})\n    {_IDENTITY}"
    )


_IDENTITY = "identity_fields names the arguments that say what is acted on, such as the customer or the order."


# --- Reading back --------------------------------------------------------------------------------


def _finder(definition: ToolDef, function: Callable[..., Any], read_back: Callable[..., Any]) -> Callable[..., Any]:
    """`read_back` with its answer as FoundEffects. A mistake in it is told once, in the log, where it
    happens: later it would only look like missing evidence."""
    told: set[str] = set()
    name = definition.name

    def tell(text: str) -> None:
        if text not in told and not trying.get():
            told.add(text)
            logger.warning("%s: %s", name, text)

    def failed(error: Exception) -> None:
        # The place and not the text, which can hold data.
        at = traceback.extract_tb(error.__traceback__)[-1]
        shared = isinstance(error, sqlite3.ProgrammingError)
        hint = ". It can run in another thread than the tool: open a new connection in each read_back"
        tell(f"read_back failed with {type(error).__name__} in {at.filename}, line {at.lineno}{hint if shared else ''}")

    def found(answer: Any) -> list[FoundEffect]:
        if answer is None or isinstance(answer, (str, Mapping)):
            tell("read_back must return a list of records. Without any, return an empty list")
            raise TypeError("read_back returned no list")
        return [effect(item) for item in answer]

    def effect(item: Any) -> FoundEffect:
        if isinstance(item, FoundEffect):
            if item.result is None:
                tell(
                    "read_back gives no result, so after a lost answer the agent is refused and does not "
                    "get the first answer. Return FoundEffect(id, fields, result=what the tool returned)"
                )
            return item
        if not isinstance(item, Mapping):
            tell(f"read_back must return records as dicts, not {type(item).__name__}")
            raise TypeError("read_back returned something else than records")
        if definition.effect_id_field is None:
            tell('add effect_id_field, the name of the field that holds the id of a record, such as "refund_id"')
            raise ValueError("effect_id_field is missing")
        needed = (definition.effect_id_field, *definition.item_identity_fields, *definition.item_content_fields)
        lacks = [field for field in needed if field not in item]
        if lacks:
            tell(
                f"read_back returned a record without {', '.join(lacks)}. "
                "Give the fields the same names as the arguments and the result of the tool"
            )
            raise ValueError("read_back returned a record without all fields")
        record = dict(item)
        if returns_text:
            tell(
                "it returns text, so read_back cannot rebuild its answer from a dict. "
                "Return FoundEffect(id, fields, result=the text)"
            )
        # The agent must get what the tool returns, and not all that the target system knows.
        answer = {name: record[name] for name in record if answers is None or name in answers}
        return FoundEffect(str(record[definition.effect_id_field]), record, None if returns_text else answer)

    try:
        returned = typing.get_type_hints(_plain(function)).get("return")
    except Exception:  # noqa: BLE001 - such as a type that exists only for the type checker
        returned = None
    returns_text = returned is str
    declared = (definition.output_schema or {}).get("properties")
    answers = declared or (returned.__annotations__ if typing.is_typeddict(returned) else None)

    async def later(answer: Any) -> list[FoundEffect]:
        try:
            answer = await answer
        except Exception as exc:
            failed(exc)
            raise
        return found(answer)

    if inspect.iscoroutinefunction(read_back):

        @functools.wraps(read_back)
        async def finder(identity: Mapping[str, Any]) -> Any:
            return await later(read_back(identity))

    else:

        @functools.wraps(read_back)
        def finder(identity: Mapping[str, Any]) -> Any:  # type: ignore[misc]
            try:
                answer = read_back(identity)
            except Exception as exc:
                failed(exc)
                raise
            return later(answer) if inspect.isawaitable(answer) else found(answer)

    finder.plotarmor_reads = read_back  # type: ignore[attr-defined]
    return finder


def same_system(one: Tool, other: Tool) -> bool:
    """Both are read back with one function of the owner. With two, such as closures over two fake
    systems, nobody can tell. Equality of objects says nothing: two systems may hold the same."""
    a, b = (getattr(tool.read_back, "plotarmor_reads", tool.read_back) for tool in (one, other))
    return a is b or (isinstance(a, types.MethodType) and isinstance(b, types.MethodType) and a == b)


def check_function(function: Any) -> None:
    """Refuse what cannot be recorded truthfully, while the program starts and not during a call."""
    if isinstance(function, str):
        raise TypeError(f'give the function, or use it as a decorator: @armor.tool(name="{function}")')
    plain = _plain(function)
    what = getattr(function, "name", None) or getattr(function, "__name__", None) or repr(type(function))
    if not inspect.isroutine(plain):
        raise TypeError(
            f"{what} is not a function. Wrap the function first, and then make the framework's tool from it"
        )
    if inspect.isgeneratorfunction(plain) or inspect.isasyncgenfunction(plain):
        raise TypeError(
            f"{what} yields its result in parts. PlotArmor cannot tell when such a call ends: "
            "return the whole result instead"
        )


def _plain(function: Any) -> Any:
    while isinstance(function, functools.partial):
        function = function.func
    return function


def _name(function: Any) -> str:
    name = _plain(function).__name__
    if name == "<lambda>":
        raise ValueError('a lambda needs a name: armor.tool(function, name="...")')
    return name


# --- Input schema --------------------------------------------------------------------------------


def input_schema(function: Callable[..., Any]) -> dict[str, Any]:
    """What the signature says, and no more. A type without a JSON form is left open."""
    signature = signature_of(function)
    if signature is None:
        return {"type": "object"}
    try:
        hints = typing.get_type_hints(_plain(function))
    except Exception:  # noqa: BLE001 - such as a type that exists only for the type checker
        hints = {}
    properties: dict[str, Any] = {}
    required = []
    is_open = False
    for parameter in signature.parameters.values():
        if parameter.kind is parameter.VAR_KEYWORD:
            is_open = True
        elif parameter.kind is parameter.VAR_POSITIONAL:
            properties[parameter.name] = {"type": "array"}
        else:
            hint = hints.get(parameter.name, parameter.annotation)
            properties[parameter.name] = _schema_of(hint)
            if parameter.default is parameter.empty:
                required.append(parameter.name)
    schema = {"type": "object", "properties": properties, "required": required}
    return schema if is_open else {**schema, "additionalProperties": False}


def _schema_of(hint: Any) -> dict[str, Any]:
    origin, args = get_origin(hint), get_args(hint)
    if origin is typing.Annotated:
        return _schema_of(args[0])
    if origin in (Union, types.UnionType):
        options = [_schema_of(arg) for arg in args]
        return {"anyOf": options} if all(options) else {}
    if origin is Literal:
        return {"enum": list(args)} if all(isinstance(arg, (str, int, bool)) for arg in args) else {}
    kind = origin or hint
    if isinstance(kind, type) and not issubclass(kind, enum.Enum):
        name = _JSON_TYPES.get(kind)
        if name == "array" and args and origin is list:
            return {"type": name, "items": _schema_of(args[0])}
        if name is not None:
            return {"type": name}
    return {}


# --- Arguments -----------------------------------------------------------------------------------


def signature_of(function: Callable[..., Any]) -> inspect.Signature | None:
    """Without the `self` of a method that is wrapped in its class body."""
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return None
    if takes_self(function):
        return signature.replace(parameters=list(signature.parameters.values())[1:])
    return signature


def takes_self(function: Callable[..., Any]) -> bool:
    if not inspect.isfunction(function):
        return False
    in_class = "." in function.__qualname__.rpartition("<locals>.")[2]
    return in_class and function.__code__.co_varnames[:1] in (("self",), ("cls",))


class Binder:
    """Maps the arguments of a call to the names of the parameters, without changing any."""

    def __init__(self, tool: Tool) -> None:
        self._signature = signature_of(tool.function)
        self._skip = 1 if takes_self(tool.function) else 0
        definition = tool.definition
        named = (*definition.identity_fields, *definition.content_fields)
        parameters = self._signature.parameters if self._signature else {}
        # A repeat may write out a default that the first call left out. It is the same write.
        self._defaults = {
            name: parameters[name].default
            for name in named
            if name in parameters and parameters[name].default is not inspect.Parameter.empty
        }

    def bind(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
        args = args[self._skip :]
        if self._signature is None:
            return {**{f"argument_{i}": value for i, value in enumerate(args, 1)}, **kwargs}
        try:
            bound = self._signature.bind(*args, **kwargs).arguments
        except TypeError:
            # The call does not fit, and the tool itself will say so. Record what was sent.
            names = [p.name for p in self._signature.parameters.values()]
            names += [f"argument_{i}" for i in range(len(names) + 1, len(args) + 1)]
            return {**dict(zip(names, args, strict=False)), **kwargs}
        out: dict[str, Any] = {}
        for name, value in bound.items():
            kind = self._signature.parameters[name].kind
            if kind is inspect.Parameter.VAR_KEYWORD:
                out.update(value)
            else:
                out[name] = list(value) if kind is inspect.Parameter.VAR_POSITIONAL else value
        for name, value in self._defaults.items():
            out.setdefault(name, value)
        return out
