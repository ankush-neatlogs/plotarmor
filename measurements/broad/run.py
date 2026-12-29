"""Prepare one isolated registry for the existing full-product runner."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from measurements.benchmark import Refused, _plan
from measurements.full_product import __main__ as runner
from plotarmor.bench import freeze
from plotarmor.bench.registry import Registry

from .checker import _agents, explicit_script
from .hashing import folder_hash

PLAN = Path(__file__).with_name("plan.json")
MODELS = ["haiku", "deepseek-1214", "flash-lite-3.5", "flash-lite-3.1"]


def situations(half: str) -> set[str]:
    offset = 50 if half == "locked" else 0
    numbers = [100 * kind + index for kind in range(1, 9) for index in (1, 2)]
    return {f"broad-{n + offset}" for n in [*numbers, 901, 902, 911, 921, 922]}


def snapshot(source: Path, target: Path, plan: dict[str, Any], paid: bool) -> str:
    """Hash the actual bytes that the benchmark will read, not a mutable source after validation."""
    half = plan["half"]
    wanted = situations(half)
    names = sorted(path.name for path in source.glob("broad-*") if path.is_dir())
    if not names or set(names) - wanted or (paid and set(names) != wanted):
        raise Refused(f"Expected the {half} situations only, all 21 for a paid run. Nothing was sent.")
    for name in names:
        folder = source / name
        (target / name).mkdir()
        for file in ("v1.json", "agents.json"):
            path = folder / file
            if folder.is_symlink() or path.is_symlink() or not path.is_file():
                raise Refused(f"{name} needs a regular {file} file. Nothing was sent.")
            copy = target / name / file
            if paid and half == "open":
                committed = subprocess.run(
                    ["git", "-C", str(runner.ROOT), "show", f"HEAD:scenarios/{name}/{file}"], capture_output=True
                )
                if committed.returncode or committed.stdout != path.read_bytes():
                    raise Refused(f"{name}/{file} does not match the pinned checkout. Nothing was sent.")
                copy.write_bytes(committed.stdout)
            else:
                shutil.copyfile(path, copy)
    digest = folder_hash(target)
    if half == "locked" and (digest != plan.get("locked_half_sha256") or folder_hash(source) != digest):
        raise Refused("The locked folder does not match the plan hash. Nothing was sent.")
    keys = [f"{name}@1" for name in names]
    suite = plan["suite"]
    if half == "open" and source == runner.SCENARIOS:
        entries = Registry(source).suite(suite)
        if [entry.key for entry in entries] != keys or not all(entry.published for entry in entries):
            raise Refused("The open folders do not match the published suite.")
        published = [{"id": e.scenario.scenario_id, "version": 1, "hash": e.sha256} for e in entries]
        (target / "published.json").write_text(json.dumps(published), encoding="utf-8")
    (target / "suites.json").write_text(json.dumps({suite: keys}), encoding="utf-8")
    registry = Registry(target)
    if problems := registry.lint():
        raise Refused(f"The {half} registry has {len(problems)} lint problems. Check the scenario folders.")
    # The commit pins the implementation and open files. The plan pins the external files.
    freeze.fix(target, suite, registry.suite(suite))
    return digest


def start(args: argparse.Namespace) -> int:
    plan = _plan(args.plan, args.half)
    paid = args.command == "run"
    if args.half == "locked":
        if not plan.get("locked_half_sha256"):
            raise Refused("The plan does not pin the locked folder hash. Nothing was sent.")
        if args.scenarios is None or args.scenarios.resolve().is_relative_to(runner.ROOT):
            raise Refused("Give --scenarios with a locked folder outside this checkout. Nothing was sent.")
    elif paid and args.scenarios is not None:
        raise Refused("A paid open run uses only scenarios in the pinned checkout. Omit --scenarios.")
    with tempfile.TemporaryDirectory(prefix="plotarmor-broad-") as temporary:
        target = Path(temporary)
        args.scenarios_sha256 = snapshot(args.scenarios or runner.SCENARIOS, target, plan, paid)
        if not paid:
            args.scripts = {}
            for entry in Registry(target).suite(plan["suite"]):
                if entry.scenario.task in args.scripts:
                    raise Refused("Two scenarios give the same task to the scripted provider.")
                args.scripts[entry.scenario.task] = explicit_script(_agents(entry.path.parent)["right"])
        return runner.execute(args, plan=plan, checkout=PLAN, scenarios=target)
