"""Validate the evidence required for offline benchmark comparisons."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

Record = Mapping[str, Any]

_FIELDS = (
    ("reservations", "reservations"),
    ("provider_usage_ids", "provider usage IDs"),
    ("seeds", "seeds"),
    ("scenario_hashes", "frozen scenario hashes"),
    ("grade_traces", "grade traces"),
    ("resume_bindings", "resume bindings"),
    ("plotarmor_trees", "matching PlotArmor/Shield trees"),
)


def _present(value: Any) -> bool:
    return value not in (None, "", (), [], {})


def _valid_hashes(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and bool(value)
        and all(
            isinstance(key, str)
            and key
            and isinstance(item, str)
            and len(item) == 64
            and all(character in "0123456789abcdef" for character in item)
            for key, item in value.items()
        )
    )


def _valid_trees(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and bool(value)
        and all(isinstance(key, str) and key and isinstance(item, str) and item for key, item in value.items())
    )


def evidence_gap(*records: Record) -> str | None:
    """Return a stable reason when records cannot support a certified comparison."""
    missing: list[str] = []
    trees: list[Mapping[str, Any]] = []
    for key, label in _FIELDS:
        if not records:
            missing.append(label)
            continue
        for record in records:
            evidence = record.get("evidence")
            if not isinstance(evidence, Mapping) or not _present(evidence.get(key)):
                if label not in missing:
                    missing.append(label)
                break
    if records:
        for record in records:
            evidence = record.get("evidence")
            if not isinstance(evidence, Mapping):
                continue
            hashes = evidence.get("scenario_hashes")
            if _present(hashes) and not _valid_hashes(hashes) and "frozen scenario hashes" not in missing:
                missing.append("frozen scenario hashes")
            found = evidence.get("plotarmor_trees")
            if _present(found) and _valid_trees(found):
                trees.append(found)
        if trees and any(tree != trees[0] for tree in trees[1:]):
            if "matching PlotArmor/Shield trees" not in missing:
                missing.append("matching PlotArmor/Shield trees")
    if not missing:
        return None
    return "missing " + ", ".join(missing)
