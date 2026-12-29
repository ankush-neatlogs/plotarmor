"""Read single fields of a provider's answer without trusting them."""

from __future__ import annotations

import json
from typing import Any


def count(usage: Any, *path: str) -> int | None:
    """A number of tokens, or None if the provider does not say one."""
    for name in path:
        usage = usage.get(name) if isinstance(usage, dict) else None
    return usage if type(usage) is int and usage >= 0 else None


def text(value: Any) -> str | None:
    if value is not None and not isinstance(value, str):
        raise TypeError("text expected")
    return value or None


def arguments(value: Any) -> dict[str, Any] | str:
    """The arguments of a tool call, or the text as it is if that is not a JSON object."""
    if isinstance(value, (list, tuple)):
        value = "".join(value)
    if isinstance(value, dict):  # some compatible servers send the object itself
        return value
    try:
        parsed = json.loads(value)
    except ValueError:
        return str(value)
    return parsed if isinstance(parsed, dict) else str(value)
