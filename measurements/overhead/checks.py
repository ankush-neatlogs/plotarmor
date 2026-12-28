"""Correctness checks that make a load measurement fail when a write is lost or doubled."""

from __future__ import annotations


class WriteCountError(RuntimeError):
    """The number of real writes does not match the number of requested writes."""


def verify_writes(requested: int, real: int, *, label: str = "load") -> None:
    if requested != real:
        difference = real - requested
        if difference < 0:
            kind = f"{abs(difference)} lost"
        else:
            kind = f"{difference} doubled"
        raise WriteCountError(
            f"{label}: claims are wrong: requested {requested} writes, "
            f"made {real} real writes ({kind})"
        )
