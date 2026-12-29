"""Shared normal forms for deterministic fake-system values."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from plotarmor.interfaces import ToolError


def text(value: Any, *, name: str) -> str:
    if not isinstance(value, str):
        raise ToolError("invalid_query", f"{name} must be text.")
    return value.strip()


def key(value: Any, *, name: str) -> str:
    value = text(value, name=name)
    if value.startswith("#"):
        value = value[1:].strip()
    return value.casefold()


def time_text(value: Any, *, name: str) -> str:
    value = text(value, name=name)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ToolError("invalid_time", f"{name} must be an ISO time.") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def equals(left: Any, right: Any) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return key(left, name="value") == key(right, name="value")
    return left == right
