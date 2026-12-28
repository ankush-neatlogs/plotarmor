"""Finds what a person named on the command line: their agent and their scenario."""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from plotarmor.contract import loads
from plotarmor.interfaces import AgentAdapter
from plotarmor.schema import Scenario


class TargetError(Exception):
    """It is not there or not what is needed. The message is for the person who typed the command."""


def agent(target: str) -> Callable[[], AgentAdapter]:
    """`MODULE:NAME` is an adapter, or a function or class that makes one. Each run gets a fresh agent if
    it can be made, because an agent that remembers the last run would not repeat it."""
    module, _, name = target.partition(":")
    if not name:
        raise TargetError(f"--agent {target}: write it as MODULE:NAME")
    if (folder := os.getcwd()) not in sys.path:
        sys.path.insert(0, folder)  # as `python -m` does
    try:
        found: Any = importlib.import_module(module)
    except Exception as exc:
        raise TargetError(f"--agent {target}: cannot import {module}: {type(exc).__name__}: {exc}") from exc
    for part in name.split("."):
        if not hasattr(found, part):
            raise TargetError(f"--agent {target}: there is no {part!r}")
        found = getattr(found, part)
    make = (lambda: found) if _is_agent(found) and not isinstance(found, type) else found
    if not callable(make) or not _is_agent(made := make()):
        kind = type(found if not callable(make) else made).__name__
        raise TargetError(f"--agent {target} gives a {kind}, not an AgentAdapter with version(), run() and stop()")
    return make


def _is_agent(found: Any) -> bool:
    return all(callable(getattr(found, name, None)) for name in ("version", "run", "stop"))


def scenario(file: str) -> Scenario:
    return Scenario.from_dict(loads(Path(file).read_bytes()))
