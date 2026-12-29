"""Validate the evidence required for offline benchmark comparisons."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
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
    ("provider_identity", "provider identity"),
)


def _valid_id_list(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and bool(value)
        and all(isinstance(item, str) and item and item == item.strip() for item in value)
        and len(set(value)) == len(value)
    )


def _valid_seeds(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and bool(value)
        and all(type(item) is int and item >= 0 for item in value)
        and len(set(value)) == len(value)
    )


def _valid_hashes(value: Any) -> bool:
    return (
        isinstance(value, Mapping)
        and bool(value)
        and all(
            isinstance(key, str)
            and key
            and key == key.strip()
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
        and all(
            isinstance(key, str)
            and key
            and key == key.strip()
            and isinstance(item, str)
            and item
            and item == item.strip()
            for key, item in value.items()
        )
    )


def _valid_provider_identity(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value) and value == value.strip()
    if not isinstance(value, Mapping) or not value:
        return False
    if not all(
        isinstance(key, str)
        and key
        and key == key.strip()
        and isinstance(item, str)
        and item
        and item == item.strip()
        for key, item in value.items()
    ):
        return False
    provider_model = {"provider", "model"}.intersection(value)
    return not provider_model or provider_model == {"provider", "model"}


_VALIDATORS: dict[str, Callable[[Any], bool]] = {
    "reservations": _valid_id_list,
    "provider_usage_ids": _valid_id_list,
    "seeds": _valid_seeds,
    "scenario_hashes": _valid_hashes,
    "grade_traces": _valid_id_list,
    "resume_bindings": _valid_id_list,
    "plotarmor_trees": _valid_trees,
    "provider_identity": _valid_provider_identity,
}


def evidence_gap(*records: Record) -> str | None:
    """Return a stable reason when records cannot support a certified comparison."""
    missing: list[str] = []
    found: dict[str, list[Any]] = {key: [] for key, _ in _FIELDS}

    for record in records:
        evidence = record.get("evidence") if isinstance(record, Mapping) else None
        if not isinstance(evidence, Mapping):
            for _, label in _FIELDS:
                if label not in missing:
                    missing.append(label)
            continue
        for key, label in _FIELDS:
            value = evidence.get(key)
            if not _VALIDATORS[key](value):
                if label not in missing:
                    missing.append(label)
            else:
                found[key].append(value)

    if not records:
        missing.extend(label for _, label in _FIELDS)
    else:
        for key, label in _FIELDS:
            values = found[key]
            if len(values) == len(records) and any(value != values[0] for value in values[1:]):
                if label not in missing:
                    missing.append(label)

    if not missing:
        return None
    return "missing " + ", ".join(missing)
