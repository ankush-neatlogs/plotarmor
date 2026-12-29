"""Find the key of a provider in what a provider sent, and take it out.

A provider has no reason to send a key back, but some quote it in an error, and a broken or hostile one can put
it anywhere. What it sent is therefore cleaned before anybody reads, passes on or stores it.
"""

from __future__ import annotations

import base64
import re
from functools import lru_cache
from typing import Any

REDACTED = "[redacted]"
_BASE64 = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/-_=")
_SHORTEST = 8  # a shorter piece of base64 or hex can stand in an answer by chance


def without_key(key: str, value: Any) -> tuple[Any, bool]:
    """The value without the key in any of its texts, and if the whole key was there.

    The whole key counts in each way of writing it that one step turns back: as it is, inside a header, with
    JSON, percent or HTML escapes, as base64 or hex, also of a longer text around it. A shortened key, as in
    "sk-a***wxyz", is taken out too, but it is not the key. A key that is cut into several texts is not found by
    this function.
    """
    key = key.strip()  # a line break after it, from a file, is never sent
    if not key:
        return value, False
    found = False

    def clean(item: Any) -> Any:
        nonlocal found
        if isinstance(item, dict):
            return {clean(name): clean(inner) for name, inner in item.items()}
        if isinstance(item, (list, tuple)):
            return type(item)(map(clean, item))
        if isinstance(item, bytes):
            item = item.decode(errors="replace")
        if not isinstance(item, str):
            return item
        text, whole = _without(key, item)
        found = found or whole
        return text

    return clean(value), found


def contains_key_in_answer(key: str, value: Any) -> bool:
    """Return whether an answer contains the whole key, including across content or argument parts."""
    if without_key(key, value)[1]:
        return True
    return without_key(key, _join_answer_parts(value))[1]


def _join_answer_parts(value: Any, field: str | None = None) -> Any:
    if isinstance(value, dict):
        return {name: _join_answer_parts(item, name) for name, item in value.items()}
    if field in {"content", "arguments"} and isinstance(value, (list, tuple)):
        return _answer_text(value)
    if isinstance(value, list):
        return [_join_answer_parts(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_join_answer_parts(item) for item in value)
    return value


def _answer_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "".join(_answer_text(item) for item in value)
    if isinstance(value, dict):
        for name in ("text", "refusal", "content", "arguments"):
            if name in value:
                return _answer_text(value[name])
    return ""


def _without(key: str, text: str) -> tuple[str, bool]:
    plain, encoded, shortened = _patterns(key)
    text, count = plain.subn(REDACTED, text)
    for pattern in encoded:
        parts, at = [], 0
        while match := pattern.search(text, at):
            # The letters around it hold a part of the key too, and the text that was encoded with it.
            start, end = match.span()
            while start > at and text[start - 1] in _BASE64:
                start -= 1
            while end < len(text) and text[end] in _BASE64:
                end += 1
            parts += [text[at:start], REDACTED]
            at, count = end, count + 1
        text = "".join([*parts, text[at:]])
    return (shortened.sub(REDACTED, text) if shortened else text), count > 0


@lru_cache(maxsize=16)
def _patterns(key: str) -> tuple[re.Pattern[str], tuple[re.Pattern[str], ...], re.Pattern[str] | None]:
    plain = re.compile("".join(map(_written, key)))
    data, encoded = key.encode(), []
    for before in range(3):  # where the key starts within three bytes decides its letters
        padded = bytes(before) + data + bytes(-(before + len(data)) % 3)
        letters = base64.b64encode(padded).decode()[-(-8 * before // 6) : 8 * (before + len(data)) // 6]
        encoded += [letters, letters.translate(str.maketrans("+/", "-_"))]
    broken = r"(?:\\+[rn]|\s)*"  # long base64 is often cut into lines
    patterns = [broken.join(map(_written, letters)) for letters in dict.fromkeys(encoded) if len(letters) >= _SHORTEST]
    if len(data) * 2 >= _SHORTEST:
        patterns.append(f"(?i:{data.hex()})")
    return plain, tuple(map(re.compile, patterns)), _shortened(key)


def _written(char: str) -> str:
    number = ord(char)
    return rf"(?:\\*{re.escape(char)}|\\+u(?i:{number:04x})|(?i:%(?:25)*{number:02x})|(?i:&#(?:0*{number}|x0*{number:x});))"


def _shortened(key: str) -> re.Pattern[str] | None:
    if len(key) <= 2:
        return None
    starts = "|".join(re.escape(key[:n]) for n in range(len(key), 2, -1))
    ends = "|".join(re.escape(key[n:]) for n in range(len(key)))
    long_ends = "|".join(re.escape(key[n:]) for n in range(len(key) - 2))
    gap = r"(?:[*•…]+|\.{3,})"
    return re.compile(rf"(?:{starts}){gap}(?:{ends})?|{gap}(?:{long_ends})")
