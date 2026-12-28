"""Small helpers shared by the framework adapters."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def missing_extra(extra: str) -> ImportError:
    return ImportError(
        f"This adapter needs the optional extra '{extra}'. "
        f"In your PlotArmor checkout, run: uv pip install -e '.[{extra}]'"
    )


def declarations(given: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    return {name: dict(settings) for name, settings in (given or {}).items()}


def take(pending: dict[str, dict[str, Any]], name: str) -> dict[str, Any]:
    return pending.pop(name, {})


def unknown_declarations(pending: Mapping[str, Any]) -> None:
    if pending:
        raise ValueError(f"declare names {', '.join(sorted(pending))}, which is not one of the tools")
