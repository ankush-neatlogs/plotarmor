"""What PlotArmor knows about a function: its input schema and the names of its arguments."""

from __future__ import annotations

import enum
import functools
import inspect
import types
import typing
from collections.abc import Callable, Mapping
from typing import Any, Literal, TypedDict, Union, get_args, get_origin

from plotarmor.interfaces import Tool
from plotarmor.schema import (
    ErrorMeaning,
    Idempotency,
    OnFailure,
    Pagination,
    ReadBack,
    SideEffectKind,
    ToolDef,
)

_JSON_TYPES = {
    str: "string", int: "integer", float: "number", bool: "boolean",
    dict: "object", list: "array", tuple: "array", type(None): "null",
}  # fmt: skip


class Declared(TypedDict, total=False):
    """What the owner can say about a tool. ToolDef explains each field.

    `read_back` is the function itself, and `settle_ms` how long after a write it may miss it.
    """

    name: str
    version: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    side_effect: SideEffectKind | Literal["read", "write", "destructive", "irreversible", "unknown"]
    timeout_ms: int | None
    permissions: tuple[str, ...]
    identity_fields: tuple[str, ...]
    content_fields: tuple[str, ...]
    idempotency: Idempotency | Literal["none", "key", "natural", "unknown"]
    key_argument: str | None
    effect_id_field: str | None
    read_back: Callable[[Mapping[str, Any]], Any] | None
    settle_ms: int
    errors: Mapping[str, ErrorMeaning | Literal["no_effect", "unknown"]]
    on_shield_failure: OnFailure | Literal["refuse", "allow"]
    pagination: Pagination | None
    redact: tuple[str, ...]
    not_applicable: Mapping[str, str]


def describe(function: Callable[..., Any], declared: Declared) -> Tool:
    """Make a Tool of a function. What nobody declared is `unknown`, never a guess."""
    given: dict[str, Any] = dict(declared)
    unknown = given.keys() - Declared.__annotations__.keys()
    if unknown:
        raise TypeError(f"a tool has no setting {', '.join(sorted(unknown))}")
    name = given.pop("name", None) or _name(function)
    read_back = given.pop("read_back", None)
    settle_ms = given.pop("settle_ms", None)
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
    definition = ToolDef(name=name, read_back=ReadBack(settle_ms or 0) if read_back else None, **given)
    return Tool(definition, function, read_back)


def check_function(function: Any) -> None:
    """Refuse what cannot be recorded truthfully, while the program starts and not during a call."""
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
