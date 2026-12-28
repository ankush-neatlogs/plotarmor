"""Strict records. The type hints of a dataclass are its contract: one reader enforces them.

A record is checked when it is built and when it is read, so an invalid one cannot exist. Unknown
keys, wrong types and broken rules raise ContractError with the path of the problem.

Plain `str` means text that is not blank, and plain `int` means a whole number from 0 to 2^53 - 1.
The JSON Schema files are generated from the same hints. schemas/README.md lists what only Python checks.
"""

from __future__ import annotations

import hashlib
import math
import re
import types
from dataclasses import MISSING, Field, fields, is_dataclass
from enum import StrEnum
from functools import cache
from typing import Annotated, Any, Literal, Self, Union, cast, get_args, get_origin, get_type_hints

from plotarmor.contract import (
    MAX_DEPTH,
    MAX_INT,
    NOT_BLANK,
    AtLeast,
    ContractError,
    Match,
    MaxItems,
    MayBeBlank,
    _plain,
    canonical_json,
    whole,
)
from plotarmor.contract import FreeText as FreeText
from plotarmor.contract import Positive as Positive

Sha256 = Annotated[str, Match(r"[0-9a-f]{64}", "a sha256 in lower case hex")]
ToolName = Annotated[str, Match(r"[A-Za-z0-9_-]{1,128}", "at most 128 letters, digits, _ and -")]


class Record:
    """Base of every contract record. Subclasses are frozen dataclasses with slots."""

    __slots__ = ()

    def __post_init__(self) -> None:
        where = type(self).__name__
        for field, hint in _hints(cast(Any, type(self))):
            value = read(hint, getattr(self, field.name), f"{where}.{field.name}")
            object.__setattr__(self, field.name, value)
        _check(self, where)

    def validate(self) -> None:
        """Rules that involve more than one field. Raise ContractError(field, message)."""

    @classmethod
    def from_dict(cls, data: Any) -> Self:
        return read(cls, data, cls.__name__)

    def to_dict(self) -> dict[str, Any]:
        return _plain(self)

    def digest(self) -> str:
        return sha256_of(self.to_dict())


def sha256_of(value: Any) -> str:
    """The hash of a JSON value. It does not depend on the order of keys."""
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def read(hint: Any, value: Any, where: str) -> Any:
    """Return `value` as the type that `hint` describes, or raise ContractError.

    It accepts the JSON form (list, text) and the Python form (tuple, enum) of the same value.
    """
    if hint is Any:
        return copy_json(value, where)
    if hint is str:
        if not isinstance(value, str) or not re.search(NOT_BLANK, value):
            raise ContractError(where, "must be a non-empty string")
        return _unicode(value, where)
    if hint is int:
        value = whole(value)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_INT:
            raise ContractError(where, f"must be a whole number from 0 to {MAX_INT}")
        return value
    if hint is bool:
        if not isinstance(value, bool):
            raise ContractError(where, "must be true or false")
        return value
    if hint is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ContractError(where, "must be a finite number")
        return float(value)
    if isinstance(hint, type) and issubclass(hint, StrEnum):
        if not isinstance(value, str) or value not in {item.value for item in hint}:
            raise ContractError(where, f"must be one of {', '.join(hint)}")
        return hint(value)
    if is_dataclass(hint):
        return _read_record(hint, value, where)
    return _read_generic(hint, value, where)


def _read_generic(hint: Any, value: Any, where: str) -> Any:
    origin, args = get_origin(hint), get_args(hint)
    if origin is Annotated:
        return _read_annotated(args[0], args[1:], value, where)
    if origin is Literal:
        if value not in args or isinstance(value, bool):
            raise ContractError(where, f"must be one of {', '.join(map(str, args))}")
        return value
    if origin in (Union, types.UnionType):
        if value is None and types.NoneType in args:
            return None
        options = [arg for arg in args if arg is not types.NoneType]
        return read(options[0] if len(options) == 1 else _pick(options, value, where), value, where)
    if origin is tuple:
        if not isinstance(value, (list, tuple)):
            raise ContractError(where, "must be a list")
        return tuple(read(args[0], item, f"{where}[{i}]") for i, item in enumerate(value))
    if origin is dict:
        if not isinstance(value, dict):
            raise ContractError(where, "must be an object")
        return {
            read(args[0], key, f"{where} key"): read(args[1], item, f"{where}.{key}")
            for key, item in value.items()
        }
    raise TypeError(f"{where}: {hint!r} has no reader")


def _read_annotated(hint: Any, rules: tuple[Any, ...], value: Any, where: str) -> Any:
    if any(isinstance(rule, MayBeBlank) for rule in rules):
        if not isinstance(value, str):
            raise ContractError(where, "must be a string")
        return _unicode(value, where)
    value = read(hint, value, where)
    for rule in rules:
        if isinstance(rule, Match) and not re.fullmatch(rule.pattern, value):
            raise ContractError(where, f"must be {rule.says}")
        size = len(value) if isinstance(value, tuple) else value
        what = " items" if isinstance(value, tuple) else ""
        if isinstance(rule, AtLeast) and size < rule.least:
            raise ContractError(where, f"must be {rule.least} or more{what}")
        if isinstance(rule, MaxItems) and size > rule.most:
            raise ContractError(where, f"must have at most {rule.most} items")
    return value


def _pick(options: list[Any], value: Any, where: str) -> Any:
    """Choose the record type of a union by its `kind`."""
    kind = value.get("kind") if isinstance(value, dict) else getattr(value, "kind", None)
    kinds = {get_args(dict_hints(option)["kind"])[0]: option for option in options}
    if not isinstance(kind, str) or kind not in kinds:
        raise ContractError(f"{where}.kind", f"must be one of {', '.join(kinds)}")
    return kinds[kind]


def _read_record(cls: Any, value: Any, where: str) -> Any:
    if isinstance(value, cls):
        if isinstance(value, Record):
            return value  # it was checked when it was built, and it is frozen
        value = {field.name: getattr(value, field.name) for field in fields(cls)}
    if not isinstance(value, dict):
        raise ContractError(where, "must be an object")
    hints = _hints(cls)
    unknown = [key for key in value if key not in {field.name for field, _ in hints}]
    if unknown:
        raise ContractError(where, f"unknown key {unknown[0]!r}")
    out = object.__new__(cls)
    for field, hint in hints:
        if field.name in value:
            item = read(hint, value[field.name], f"{where}.{field.name}")
        elif field.default is not MISSING:
            item = field.default
        elif field.default_factory is not MISSING:
            item = field.default_factory()
        else:
            raise ContractError(where, f"missing key {field.name!r}")
        object.__setattr__(out, field.name, item)
    if isinstance(out, Record):
        _check(out, where)
    return out


def _check(record: Record, where: str) -> None:
    try:
        record.validate()
    except ContractError as exc:
        raise ContractError(f"{where}.{exc.path}", exc.message) from None


def has_default(field: Field[Any]) -> bool:
    return field.default is not MISSING or field.default_factory is not MISSING


@cache
def dict_hints(cls: type) -> dict[str, Any]:
    return get_type_hints(cls, include_extras=True)


@cache
def _hints(cls: type) -> tuple[tuple[Field[Any], Any], ...]:
    hints = dict_hints(cls)
    return tuple((field, hints[field.name]) for field in fields(cls))


def copy_json(value: Any, where: str = "value", depth: int = 0) -> Any:
    """Copy a JSON value, so a later change to the original does not change the record."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _unicode(str(value), where)
    if isinstance(value, (int, float)):
        if not -MAX_INT <= value <= MAX_INT:  # also NaN and Infinity
            raise ContractError(where, f"must be a number of at most {MAX_INT}, with either sign")
        return int(value) if isinstance(value, int) else value
    if depth >= MAX_DEPTH:
        raise ContractError(where, f"is nested more than {MAX_DEPTH} levels deep")
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise ContractError(where, "has a key that is not text")
        return {
            _unicode(key, where): copy_json(item, f"{where}.{key}", depth + 1) for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [copy_json(item, f"{where}[{i}]", depth + 1) for i, item in enumerate(value)]
    raise ContractError(where, f"must be a JSON value, not {type(value).__name__}")


def _unicode(value: str, where: str) -> str:
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ContractError(where, "contains text that is not valid Unicode") from None
    return value
