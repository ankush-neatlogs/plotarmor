"""Run tau2-bench with its own command line, without PlotArmor or with it.

    python measurements/tau2/run.py --repo CHECKOUT --out FOLDER [--guard] [--chosen [SHARE]] run [any option of `tau2 run`]
    python measurements/tau2/run.py --repo CHECKOUT --tasks
    python measurements/tau2/run.py --repo CHECKOUT --replay expected|published [--findings FILE]
    python measurements/tau2/run.py --repo CHECKOUT --compare RAW_FOLDER GUARD_FOLDER [...]

Use the Python of the benchmark's environment. Without `--guard` a run is their `tau2` and nothing else.
`--chosen` adds the committed tasks of the `--domain` as `--task-ids`, or with a share such as 0.5 that
part from the front of the list. `--tasks`, `--replay` and `--compare` call no model.

A run with a model costs money and is started through `measurements.tau2.gate`, which holds the key and
decides which model may be called. Their code makes every model call, and none is made here.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]  # this is run as a script, from any folder

from measurements import checkout, plans, rerun_manifest  # noqa: E402
from measurements.tau2 import replay, report, tasks  # noqa: E402
from measurements.tau2.guard import put_in_front, sha256_of  # noqa: E402

COMMIT = tasks.COMMIT
RECORD, STARTED = report.RECORD, report.STARTED


def main() -> int:
    parser = argparse.ArgumentParser(prog="tau2", description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", required=True, type=Path, help="a checkout of the benchmark")
    parser.add_argument("--out", type=Path, help="a folder of ours for the runs. Nothing is written into the checkout")
    parser.add_argument("--guard", action="store_true", help="put PlotArmor in guard mode in front of the tools")
    parser.add_argument("--declarations", default="1", help="the version of what PlotArmor is told about the tools")
    parser.add_argument(
        "--chosen",
        nargs="?",
        type=float,
        const=1.0,
        metavar="SHARE",
        help="run the committed tasks of the domain, or this share from the front of its list",
    )
    parser.add_argument("--tasks", action="store_true", help="check the committed tasks and say what they can show")
    parser.add_argument("--replay", choices=("expected", "published"), help="play calls again, without a model")
    parser.add_argument("--findings", type=Path, help="with --replay: write every finding to this file")
    parser.add_argument(
        "--compare", nargs="+", type=Path, metavar="FOLDER", help="finished runs in pairs: without guard, with guard"
    )
    # An optional share must not consume the benchmark's subcommand.
    args = sys.argv[1:]
    if "--chosen" in args:
        index = args.index("--chosen")
        if args[index + 1 : index + 2] == ["run"]:
            args[index] = "--chosen=1"
    ours, theirs = parser.parse_known_args(args)
    repo = checked(ours.repo)
    if ours.tasks:
        print(tasks.report(repo))
        return 0
    if ours.compare:
        result = report.compare(ours.compare)
        print(result)
        return int(result.startswith("NOT COMPARED"))
    declared = declarations(ours.declarations)
    if ours.replay:
        result = replay.play(load(repo, None), getattr(replay, ours.replay)(repo), declared)
        if ours.findings:
            ours.findings.write_text(json.dumps(result, indent=1), encoding="utf-8")
        print(replay.summary(result))
        return 0
    if ours.out is None or theirs[:1] != ["run"]:
        parser.error("a run needs --out FOLDER and then `run` with the options of the benchmark")
    rerun_manifest.require_bound("tau2", sys.argv)
    if ours.chosen is not None:
        theirs += ["--task-ids", *tasks.front(_option(theirs, "--domain"), ours.chosen)]
    about = {**checkout.product(ROOT, "tau2"), "plan_sha256": os.environ.get(plans.SHA256), "guard": ours.guard}
    if ours.guard:
        about.update(declarations=declared.VERSION, declarations_sha256=sha256_of(declared))
    record = keep_apart(ours.out, _option(theirs, "--save-to"), about)
    tau2 = load(repo, ours.out)
    if ours.guard:
        put_guard_in_front(tau2, about, record)
    sys.argv = ["tau2", *theirs]
    return int(tau2.main() or 0)


def checked(repo: Path) -> Path:
    checkout.unchanged(repo, COMMIT, "tau2")
    return repo.resolve()


def declarations(version: str) -> ModuleType:
    name = "declarations" if version == "1" else f"declarations_{version}"
    return importlib.import_module(f"measurements.tau2.{name}")


def load(repo: Path, out: Path | None) -> Any:
    """Their modules, from the pinned commit and without a change. Their data is read through a link in
    `out`, so that runs are saved there and not in the checkout."""
    checkout.read_no_caches()
    if out is not None:
        for name in ("tau2", "voice"):
            link = out / name
            out.mkdir(parents=True, exist_ok=True)
            if not link.exists():
                link.symlink_to(repo / "data" / name, target_is_directory=True)
        os.environ["TAU2_DATA_DIR"] = str(out.resolve())
    sys.path.insert(0, str(repo / "src"))
    from tau2.cli import main as theirs
    from tau2.data_model.message import ToolCall, ToolMessage
    from tau2.data_model.tasks import Task
    from tau2.registry import registry
    from tau2.runner import build

    return SimpleNamespace(main=theirs, build=build, registry=registry, ToolCall=ToolCall, ToolMessage=ToolMessage, Task=Task)


def put_guard_in_front(tau2: Any, about: dict[str, Any], record: Path) -> None:
    """One name in their module: the function that builds a conversation. The environment that it has
    built gets PlotArmor in front of its tools. The grader builds its own environments, without it."""
    build = tau2.build.build_text_orchestrator
    declared = declarations(about["declarations"])
    about = {name: about[name] for name in ("commit", "declarations", "declarations_sha256")}
    lock = threading.Lock()

    def with_guard(config: Any, task: Any, **more: Any) -> Any:
        conversation = build(config, task, **more)
        guard = put_in_front(conversation.environment, tau2.ToolMessage, declared)
        conversation.run = _recorded(conversation.run, guard, {**about, "simulation": conversation.simulation_id, "task": task.id})
        return conversation

    def _recorded(run: Callable[[], Any], guard: Any, line: dict[str, Any]) -> Callable[[], Any]:
        def run_and_record() -> Any:
            try:
                return run()
            finally:
                guard.close()
                line.update(calls=guard.did, lookups=guard.lookups, waited_s=round(guard.waited, 3))
                with lock, record.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(line) + "\n")

        return run_and_record

    tau2.build.build_text_orchestrator = with_guard


def keep_apart(out: Path, name: str, about: dict[str, Any]) -> Path:
    """A run with PlotArmor and one without never share a folder: resuming would mix them. Both sides note
    here which PlotArmor started them, because nobody can add that later, and go on only with the same one."""
    root = (out / "simulations").resolve()
    if not name or Path(name).name != name or name in (".", "..") or (root / name).is_symlink():
        raise SystemExit("tau2: give one run name, not a path, for --save-to")
    if os.environ.get("PLOTARMOR_TAU2_RUNS") != str(root):
        raise SystemExit("tau2: use the budget gate with the original --out folder")
    folder = root / name
    note, record = folder / STARTED, folder / RECORD
    if folder.exists() and any(folder.iterdir()):
        if record.exists() != about["guard"]:
            other = "without" if about["guard"] else "with"
            raise SystemExit(f"tau2: {folder} holds a run {other} PlotArmor. Take another name for --save-to")
        if not note.is_file() or json.loads(note.read_text(encoding="utf-8")) != about:
            raise SystemExit(f"tau2: {folder} was not started by this PlotArmor. Take another folder for --out")
        return record
    folder.mkdir(parents=True, exist_ok=True)
    note.write_text(json.dumps(about), encoding="utf-8")
    if about["guard"]:
        record.touch()
    return record


def _option(theirs: list[str], name: str) -> str:
    option = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    option.add_argument(name, dest="value")
    value = option.parse_known_args(theirs)[0].value
    if value is None:
        raise SystemExit(f"tau2: give {name} to `run`")
    return str(value)


if __name__ == "__main__":
    sys.exit(main())
