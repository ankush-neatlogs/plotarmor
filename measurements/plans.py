"""The committed plans of the benchmarks.

    python -m measurements.plans        # says which plans there are, and whether one is still open

A report compares only runs that one of these plans describes. A plan whose PlotArmor is not pinned yet
describes no run.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

FILE = Path(__file__).with_suffix(".json")
MODELS = Path(__file__).parent / "tau2" / "models.json"
GOOGLE_MODELS = Path(__file__).parent / "full_product" / "models.json"
FULL = re.compile(r"[0-9a-f]{40}")
HASH = re.compile(r"[0-9a-f]{64}")
SHA256 = "PLOTARMOR_PLAN_SHA256"  # the starter tells its runners from which plan it started them
_PIN_FIELDS = ("commit", "shield_tree")


@dataclass(frozen=True)
class Plan:
    benchmark: str
    model: str  # the short name in models.json
    shield: str
    commits: tuple[str, ...]  # of PlotArmor, as the runs recorded them. None while the plan is open
    settings: Mapping[str, Any]  # what the benchmark has in common for all models
    own: Mapping[str, Any]  # the rest of this plan
    stop_at: datetime | None = None  # nothing runs after this
    shield_tree: str | None = None  # the git tree of src/plotarmor/shield at the pinned commit
    plan_sha256: str = ""  # of all that the file says about this plan, without the pin

    @property
    def first(self) -> bool:
        """The runs with the first Shield did not record everything that later ones have to."""
        return self.shield == "first"

    @property
    def declarations(self) -> str:
        return str(self.own.get("declarations", self.settings.get("declarations", "")))

    @property
    def guard_only(self) -> bool:
        return bool(self.own.get("guard_only", False))

    @property
    def title(self) -> str:
        shield = "first Shield" if self.first else "second Shield"
        return f"{self.model}, {shield}" + (f", declarations version {self.declarations}" if self.guard_only else "")


class NoPlan(ValueError):
    pass


def load() -> tuple[Plan, ...]:
    return read(FILE.read_bytes())


def read(content: bytes) -> tuple[Plan, ...]:
    data = json.loads(content, object_pairs_hook=_once)
    plans = []
    for given in data["plans"]:
        shield = data["shields"][given["shield"]]
        commits = given.get("commits") or ([shield["commit"]] if shield.get("commit") is not None else [])
        if any(not isinstance(commit, str) or not FULL.fullmatch(commit) for commit in commits):
            raise NoPlan(f"plans: give the full commit of PlotArmor, all 40 characters, not {commits}")
        tree = shield.get("shield_tree")
        if commits and "commit" in shield and (not isinstance(tree, str) or not FULL.fullmatch(tree)):
            raise NoPlan(f"plans: the pin needs shield_tree too, all 40 characters, not {tree!r}")
        if given.get("recorded_short"):
            commits = [commit[:7] for commit in commits]
        plans.append(
            Plan(
                given["benchmark"],
                given["model"],
                given["shield"],
                tuple(commits),
                data["benchmarks"][given["benchmark"]],
                given,
                datetime.fromisoformat(shield["stop_at"]) if "stop_at" in shield else None,
                tree,
                _sha256(data, given),
            )
        )
    taken = [(plan.benchmark, plan.model, plan.declarations, commit) for plan in plans for commit in plan.commits]
    names = [(plan.benchmark, plan.model, plan.shield, plan.declarations) for plan in plans]
    if len(set(taken)) != len(taken) or len(set(names)) != len(names):
        raise NoPlan("plans: two plans describe the same runs")
    return tuple(plans)


def find(benchmark: str, model: str, commits: Iterable[Any], declarations: str | None = None) -> Plan:
    """The plan of these runs, including their declaration version when one is named."""
    recorded = set(commits)
    ours = [plan for plan in load() if (plan.benchmark, plan.model) == (benchmark, model)]
    for plan in ours:
        if declarations is not None and plan.declarations != declarations:
            continue
        if plan.commits and recorded == set(plan.commits):
            return plan
    still_open = "".join(
        f". The plan for the {plan.shield} Shield is not pinned yet" for plan in ours if not plan.commits
    )
    raise NoPlan(
        f"no committed plan for {model} on {benchmark} with PlotArmor {sorted(map(str, recorded))}{still_open}"
    )


def check_start(plan: Plan, *records: Mapping[str, Any]) -> str:
    """What each side noted when it started: the PlotArmor of the plan, with its Shield, and the hash of the
    plan, which it returns. Another plan may join the file later, so the hash is not that of the file."""
    if not plan.commits or (not plan.first and not plan.shield_tree):
        raise NoPlan("the plan is open: it has no complete PlotArmor and Shield pin")
    if not HASH.fullmatch(plan.plan_sha256) or plan.plan_sha256 == "0" * 64:
        raise NoPlan("the plan has no valid hash")
    for record in records:
        shield = record["trees"]["src/plotarmor/shield"]
        if record["commit"] not in plan.commits or (not plan.first and shield != plan.shield_tree):
            raise ValueError(
                f"started by PlotArmor {record['commit']} with the Shield {shield}. The plan has {plan.commits[0]} "
                f"with {plan.shield_tree}"
            )
    hashes = [record.get("plan_sha256") for record in records]
    if not hashes or any(not isinstance(value, str) or not HASH.fullmatch(value) or value == "0" * 64 for value in hashes):
        raise ValueError("the sides were not all started from one valid plan hash")
    if len(set(hashes)) != 1 or hashes[0] != plan.plan_sha256:
        raise ValueError("the sides were not all started from this plan as it stands in the file now")
    return hashes[0]


def _sha256(data: Mapping[str, Any], given: Mapping[str, Any]) -> str:
    """Of what this plan rests on: its own row, its model, its benchmark and its Shield. The pin is filled in
    later, so it does not count."""
    shield = {name: value for name, value in data["shields"][given["shield"]].items() if name not in _PIN_FIELDS}
    about = [given, data["models"][given["model"]], data["benchmarks"][given["benchmark"]], shield]
    return hashlib.sha256(json.dumps(about, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def gets_seed(plan: Plan) -> bool:
    """Only tau2-bench sends one, and the Responses API takes none."""
    return "seed" in plan.settings["sent_to_openrouter"] and models()[plan.model]["route"] == "openrouter"


def models() -> dict[str, dict[str, Any]]:
    """The pinned settings by short name."""
    known = json.loads(MODELS.read_text(encoding="utf-8"))
    google_models = json.loads(GOOGLE_MODELS.read_text(encoding="utf-8"))
    known.update({name: about for name, about in google_models.items() if isinstance(about, dict) and about.get("route") == "google"})
    return {name: about for name, about in known.items() if name != "about"}


def short_name(model: str) -> str:
    for name, about in models().items():
        if about["model"] == model:
            return name
    raise NoPlan(f"{model} is in no plan")


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({name for name, _ in pairs}) != len(pairs):
        raise NoPlan("a name is given twice in one object of the plans")
    return dict(pairs)


def main() -> int:
    for plan in load():
        print(f"{plan.benchmark:<11} {plan.title:<30} {', '.join(plan.commits) or 'NOT PINNED YET'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
