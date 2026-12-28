"""The one text form of a JSON value, as in RFC 8785 (JCS). Every hash and signature is made of it.

The same data gives the same bytes in Python and in JavaScript: 1.0 is written as 1, and keys are in
the order of their UTF-16 code units. tests/contracts/canonical.json has vectors for other languages.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import Decimal
from json.encoder import encode_basestring as _quote  # type: ignore[attr-defined]
from typing import Any

MAX_INT = 2**53 - 1  # the largest whole number that JavaScript reads exactly


def canonical_json(value: Any) -> str:
    """Raises ValueError or TypeError for data without an exact JSON form: NaN, a whole number that a
    64-bit float cannot hold, half of a surrogate pair, or a Python object."""
    out: list[str] = []
    _write(value, out)
    return "".join(out)


def _write(value: Any, out: list[str]) -> None:
    if isinstance(value, str):
        out.append(_text(value))
    elif value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, (int, float)):
        out.append(_number(value))
    elif isinstance(value, Mapping):
        separator = "{"
        for key in _ordered(value):
            out.append(f"{separator}{_text(key)}:")
            _write(value[key], out)
            separator = ","
        out.append("}" if value else "{}")
    elif isinstance(value, (list, tuple)):
        separator = "["
        for item in value:
            out.append(separator)
            _write(item, out)
            separator = ","
        out.append("]" if value else "[]")
    else:
        raise TypeError(f"{type(value).__name__} has no JSON form")


def _ordered(value: Mapping[str, Any]) -> list[str]:
    if any(not isinstance(key, str) for key in value):
        raise TypeError("a key is not text")
    if all(map(str.isascii, value)):
        return sorted(value)
    return sorted(value, key=lambda key: key.encode("utf-16-be"))  # fails for half a surrogate pair


def _text(value: str) -> str:
    if not value.isascii():
        value.encode()
    return str(_quote(value))


def _number(value: int | float) -> str:
    """As JavaScript writes the same number."""
    if isinstance(value, int):
        if -MAX_INT <= value <= MAX_INT:
            return int.__repr__(value)
        try:
            exact = int(float(value)) == value
        except OverflowError:
            exact = False
        if not exact:
            raise ValueError("a whole number is too large to be exact in JSON")
        value = float(value)
    if not math.isfinite(value):
        raise ValueError("NaN and Infinity have no JSON form")
    if value == 0:
        return "0"
    # Python and JavaScript choose the same shortest digits, and differ only in where the point goes.
    sign, numbers, exponent = Decimal(float.__repr__(value)).as_tuple()
    assert isinstance(exponent, int)
    digits = "".join(map(str, numbers))
    point = len(digits) + exponent
    digits = digits.rstrip("0")
    if len(digits) <= point <= 21:
        text = digits.ljust(point, "0")
    elif 0 < point <= 21:
        text = f"{digits[:point]}.{digits[point:]}"
    elif -6 < point <= 0:
        text = f"0.{'0' * -point}{digits}"
    else:
        mantissa = digits if len(digits) == 1 else f"{digits[0]}.{digits[1:]}"
        text = f"{mantissa}e{point - 1:+d}"
    return f"-{text}" if sign else text
