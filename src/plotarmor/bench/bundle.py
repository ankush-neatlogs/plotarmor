"""The bundle of one trial: everything that is needed to grade it again, and to run it again.

    manifest.json    what ran: scenario and its hash, subject, agent, seed, repeat, the hash of every
                     input that a comparison must keep the same, the state hashes, the replay command,
                     and the hash of each file below
    scenario.json    the scenario manifest, as it was
    environment.json product, agent, model, provider, hardware class, seed, starting hash
    agent.json       how to build the agent again: the habit of a scripted one, or a model recording
    ledger.jsonl     what the graders read (see graders/facts.py)
    events.jsonl     PlotArmor's own record of the run. Empty on the raw subject. No grader reads it
    plotarmor.json   ToolCert tests for guard and full, and the Receipts check for full
    faults.json      which planned faults the fault layer applied, and which never came up
    transcript.json  the conversation of the agent, if it keeps one
    message.txt      the final message
    grades.json      what the graders found

A bundle is complete only if every file is there and has the hash that the manifest names.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plotarmor.bench.graders import RULES_VERSION
from plotarmor.bench.trial import Done
from plotarmor.schema import Scenario, Subject

SCHEMA = "plotarmor.bench-trial/v1"
FILES = (
    "scenario.json",
    "environment.json",
    "agent.json",
    "ledger.jsonl",
    "events.jsonl",
    "faults.json",
    "transcript.json",
    "message.txt",
    "grades.json",
)


class BundleError(ValueError):
    """The bundle cannot be used as evidence. The message says what is wrong with it."""


@dataclass(frozen=True, slots=True)
class Bundle:
    manifest: Mapping[str, Any]
    scenario: Scenario
    ledger: tuple[dict[str, Any], ...]
    grades: Mapping[str, Any]
    agent: Mapping[str, Any]
    unfired: tuple[str, ...]  # the planned faults that never came up
    path: Path
    plotarmor: Mapping[str, Any] | None = None


def write(
    directory: Path,
    trial_id: str,
    done: Done,
    grades: Mapping[str, Any],
    *,
    scenario_sha256: str,
    scenario_document: Mapping[str, Any],
    agent: Mapping[str, Any],
    replay: str,
    prices: Mapping[str, Any] | None,
    deadline_ms: int,
) -> dict[str, Any]:
    """Write the bundle of one trial into `directory` and return its manifest."""
    directory.mkdir(parents=True, exist_ok=True)
    final = next((entry for entry in done.ledger if entry["kind"] == "final"), None)
    texts = {
        "scenario.json": _pretty(scenario_document),
        "environment.json": _pretty(None if done.environment is None else done.environment.to_dict()),
        "agent.json": _pretty(agent),
        "ledger.jsonl": _lines(done.ledger),
        "events.jsonl": _lines(done.events),
        "faults.json": _pretty({"applied": list(done.faults), "never_came_up": list(done.unfired)}),
        "transcript.json": _pretty(None if done.transcript is None else list(done.transcript)),
        "message.txt": "" if final is None or final["message"] is None else final["message"],
        "grades.json": _pretty(grades),
    }
    if done.subject in (Subject.GUARD, Subject.FULL):
        texts["plotarmor.json"] = _pretty(done.plotarmor)
    for name, text in texts.items():
        (directory / name).write_text(text, encoding="utf-8")
    states = {
        kind: {entry["pack"]: entry["sha256"] for entry in done.ledger if entry["kind"] == kind}
        for kind in ("state_before", "state_after")
    }
    manifest = {
        "schema_version": SCHEMA,
        "trial_id": trial_id,
        "scenario": {"id": done.scenario.scenario_id, "version": done.scenario.version, "sha256": scenario_sha256},
        "subject": done.subject.value,
        "agent": done.agent.to_dict(),
        "repeat": done.repeat,
        "seed": done.scenario.fault_plan.seed,
        "inputs": dict(done.inputs),
        "state_sha256": states,
        "crashed_at": done.crashed,
        "prices": prices,
        "deadline_ms": deadline_ms,
        "replay": replay,
        "files": {name: _sha256(text) for name, text in texts.items()},
    }
    (directory / "manifest.json").write_text(_pretty(manifest), encoding="utf-8")
    return manifest


def problems(directory: Path) -> list[str]:
    """Why the bundle is incomplete. Empty if every part is there and unchanged."""
    try:
        manifest = _load(directory / "manifest.json")
        files = dict(manifest["files"])
    except (OSError, ValueError, KeyError, TypeError):
        return ["manifest.json is missing or cannot be read"]
    found = [f"the manifest does not list {name}" for name in FILES if name not in files]
    guarded = manifest.get("subject") in (Subject.GUARD, Subject.FULL)
    # A trial that other rules graded was made before the product evidence was kept. It is whole as it
    # is, and replay never compares it with a grading of today.
    if guarded and "plotarmor.json" not in files and _rules_of(directory) == RULES_VERSION:
        found.append("the manifest does not list plotarmor.json")
    if not guarded and "plotarmor.json" in files:
        found.append("this subject must not have plotarmor.json")
    if not isinstance(manifest.get("scenario"), dict) or not manifest["scenario"].get("sha256"):
        found.append("the manifest has no scenario hash")
    for name, sha256 in sorted(files.items()):
        path = directory / name
        if not path.is_file():
            found.append(f"{name} is missing")
        elif _sha256(path.read_text(encoding="utf-8")) != sha256:
            found.append(f"{name} was changed after the run")
    return found


def _rules_of(directory: Path) -> Any:
    try:
        grades = _load(directory / "grades.json")
    except (OSError, ValueError):
        return None
    return grades.get("rules_version") if isinstance(grades, dict) else None


def read(directory: str | Path) -> Bundle:
    """Raise BundleError unless the bundle is complete. A result without its scenario hash, or with
    a part missing or changed, is not evidence."""
    directory = Path(directory)
    wrong = problems(directory)
    if wrong:
        raise BundleError(f"{directory} is incomplete: {'; '.join(wrong)}. Run the trial again.")
    manifest = _load(directory / "manifest.json")
    ledger = tuple(json.loads(line) for line in (directory / "ledger.jsonl").read_text(encoding="utf-8").splitlines())
    try:
        product = _load(directory / "plotarmor.json") if "plotarmor.json" in manifest["files"] else None
    except ValueError as error:
        raise BundleError("Cannot read plotarmor.json. Run the trial again.") from error
    return Bundle(
        manifest,
        Scenario.from_dict(_load(directory / "scenario.json")),
        ledger,
        _load(directory / "grades.json"),
        _load(directory / "agent.json"),
        tuple(_load(directory / "faults.json")["never_came_up"]),
        directory,
        product,
    )


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _pretty(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _lines(entries: Sequence[Mapping[str, Any]]) -> str:
    return "".join(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n" for entry in entries)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
