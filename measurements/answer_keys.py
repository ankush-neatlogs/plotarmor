"""Whether a provider sent our key back, also cut into the parts of one answer.

The product has this since 29 December 2026. It stands here too, so that a comparison can use the product exactly as it
was in the earlier runs.
"""

from __future__ import annotations

from typing import Any

from plotarmor.models.keys import without_key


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
