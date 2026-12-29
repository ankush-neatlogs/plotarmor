"""One hash for everything that decides a result, fixed before a model is measured.

    scenarios   the published hash of each scenario of the suite
    prompt      the system prompt of the agent under test
    tools       every tool text and argument schema as the agent sees it, and the code of the fake
                systems and of the faults
    graders     the code that grades a trial, and its rules version
    agent       the loop that runs the model

`plotarmor bench freeze` writes the hash with the time into `freeze.json` beside the scenarios. A run
with a model starts only if what it would run is what was fixed, and its report shows the hash and
the time. After the first full result of a model nothing of this may change, except to repair a
defect of the benchmark itself, and then everything is run again. A scenario may be added before it
is run: that is a new entry, and the report says when it was added.
"""

from __future__ import annotations

import hashlib
import inspect
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import plotarmor.reference.agent
import plotarmor.sandbox
from plotarmor.bench import graders, live
from plotarmor.bench.environment import World
from plotarmor.bench.registry import Entry
from plotarmor.reference import SYSTEM_PROMPT
from plotarmor.schema import sha256_of

FILE = "freeze.json"
FIXED = ("prompt", "tools", "graders", "agent")  # what may not change at all. Scenarios may be added.


def current(entries: Sequence[Entry]) -> dict[str, Any]:
    """What a run of these scenarios would use now: its parts, and one hash over them."""
    seen: dict[str, Any] = {}
    for entry in entries:
        tools = World(entry.scenario).tools()
        for name in entry.scenario.tools:
            tool = tools[name][1]
            seen[name] = [inspect.getdoc(tool.function) or name, tool.definition.input_schema]
    scenarios = {entry.key: entry.sha256 for entry in entries}
    parts = {
        "scenarios": sha256_of(scenarios),
        "prompt": sha256_of(SYSTEM_PROMPT),
        "tools": sha256_of([seen, _code(Path(plotarmor.sandbox.__file__).parent), _code(Path(plotarmor.sandbox.__file__).parent.parent / "faults")]),
        "graders": sha256_of([graders.RULES_VERSION, _code(Path(graders.__file__).parent)]),
        "agent": sha256_of([_code(Path(plotarmor.reference.agent.__file__)), _code(Path(live.__file__))]),
    }
    return {"hash": sha256_of(parts), "parts": parts, "scenarios": scenarios}


def fix(root: Path, suite: str, entries: Sequence[Entry], now: datetime | None = None) -> dict[str, Any]:
    """Fix what the suite uses now. Returns the entry, which is the last one if nothing has changed."""
    listed = _read(root)
    found = current(entries)
    last = next((entry for entry in reversed(listed) if entry["suite"] == suite), None)
    if last is not None and last["hash"] == found["hash"]:
        return dict(last)
    made = {"suite": suite, "fixed_at": (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ"), **found}
    (root / FILE).write_text(json.dumps([*listed, made], indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return made


def check(root: Path, suite: str, entries: Sequence[Entry]) -> dict[str, Any]:
    """How a run of these scenarios stands to what was fixed, for its manifest.

    `problem` says why the run is not the frozen one, and is None if it is. `fixed_at` is since
    when nothing but the list of scenarios has changed, and `added` names the scenarios that came
    later with their time.
    """
    found = current(entries)
    mine = [entry for entry in _read(root) if entry["suite"] == suite]
    if not mine:
        return {"hash": found["hash"], "fixed_at": None, "added": [], "problem": f"Nothing is fixed for the suite {suite}. Run: plotarmor bench freeze --suite {suite}"}
    last = mine[-1]
    changed = [name for name in FIXED if last["parts"][name] != found["parts"][name]]
    moved = sorted(key for key, sha in found["scenarios"].items() if last["scenarios"].get(key, sha) != sha)
    new = sorted(key for key in found["scenarios"] if key not in last["scenarios"])
    problem = None
    if changed or moved or new:
        what = [*(f"the {name}" for name in changed), *(f"the scenario {key}" for key in moved), *(f"the new scenario {key}" for key in new)]
        problem = (
            f"Since the freeze of {last['fixed_at']} this has changed: {', '.join(what)}. Fix it again with "
            f"`plotarmor bench freeze --suite {suite}` before any model is measured, and never after the first full result."
        )
    # Since when the parts that may not change are what they are now.
    same = [entry for entry in mine if all(entry["parts"][name] == last["parts"][name] for name in FIXED)]
    first = same[0]
    added = [{"scenario": key, "at": next(entry["fixed_at"] for entry in same if key in entry["scenarios"])} for key in sorted(last["scenarios"]) if key not in first["scenarios"]]
    return {"hash": last["hash"], "fixed_at": first["fixed_at"], "last_fixed_at": last["fixed_at"], "added": added, "problem": problem}


def _read(root: Path) -> list[dict[str, Any]]:
    path = root / FILE
    if not path.is_file():
        return []
    listed: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return listed


def _code(path: Path) -> dict[str, str]:
    """The hash of each Python file of a module or a package."""
    files = [path] if path.is_file() else sorted(path.rglob("*.py"))
    return {file.name if path.is_file() else file.relative_to(path).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest() for file in files}
