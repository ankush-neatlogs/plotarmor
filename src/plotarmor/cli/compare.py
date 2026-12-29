"""Compare one agent file at two repository commits with the same scripted fault."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from plotarmor.cli import compare_result
from plotarmor.contract import FAULT_NAMES

DEFAULT_FAULT = "timeout_after_effect"
DEFAULT_RUNS = 10
DEFAULT_HEAD_WRONG = 0.8
DEFAULT_BASE_WRONG = 0.2
_SHA = re.compile(r"[0-9a-f]{40}")


class CompareError(ValueError):
    """The comparison cannot produce a result."""


_CHILD = r'''
import json
import sys
import tempfile
from pathlib import Path

from plotarmor.cli.own import OwnJob
from plotarmor.faults import FaultLayer
from plotarmor.schema import FaultKind, FaultPlan, FaultSpec, ExitStatus


def count_matches(state, fields):
    total = 0
    for records in state.values():
        for record in records:
            if all(record.get(name) == value for name, value in fields.items()):
                total += 1
    return total


def main():
    file, fault_name, requested_tool, repeats, guard_text = (
        sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]
    )
    job = OwnJob(file, guard_text == "1", repeats, lambda _: None)
    writes = [name for name, tool in job.tools.items() if tool.definition.writes]
    tool = requested_tool or (writes[0] if len(writes) == 1 else "")
    if not tool:
        raise ValueError("--tool is required when the agent has zero or more than one write tool")
    if tool not in job.tools:
        raise ValueError(f"the agent has no tool {tool!r}")
    plan = FaultPlan(1, (FaultSpec("fault-1", FaultKind(fault_name), tool),))
    FaultLayer(plan, _Notes()).validate(list(job.tools.values()))
    requests = tuple(request for request in (job._said.asked or ()) if job.tools[request.tool].definition.writes)
    if not requests:
        raise ValueError("the agent has no written request in armor.assessment(asked=...)")
    runs = []
    for _ in range(repeats):
        before = None
        try:
            job._start_fresh()
            before = job._state() if job._said.state is not None else None
            with tempfile.TemporaryDirectory(prefix="plotarmor-compare-run-") as home:
                trial = job.run(plan, home)
            if trial.unfired:
                runs.append({"status": "missing", "reason": "the injected fault did not fire"})
                continue
            if trial.result.status is not ExitStatus.COMPLETED or trial.result.error is not None:
                runs.append({"status": "error", "reason": "the agent did not complete"})
                continue
            after = job._state() if job._said.state is not None else None
            if before is None or after is None:
                runs.append({"status": "missing", "reason": "the test system has no state function"})
                continue
            good = True
            for request in requests:
                before_count = count_matches(before, request.fields)
                after_count = count_matches(after, request.fields)
                if after_count - before_count != request.count:
                    good = False
                    break
            runs.append({"status": "right" if good else "wrong"})
        except KeyboardInterrupt:
            raise
        except Exception as error:
            runs.append({"status": "error", "reason": f"{type(error).__name__}: {error}"})
    counts = {name: sum(run["status"] == name for run in runs) for name in ("right", "wrong", "error", "missing")}
    print(json.dumps({"tool": tool, "runs": runs, "counts": counts}, ensure_ascii=False))


class _Notes:
    def record(self, body):
        return True


main()
'''


def run(
    file: str | os.PathLike[str],
    *,
    base: str,
    head: str,
    fault: str = DEFAULT_FAULT,
    tool: str | None = None,
    repeats: int = DEFAULT_RUNS,
    identifier: str | None = None,
    output_dir: str | os.PathLike[str] | None = None,
    guard: bool = False,
    head_wrong_at_least: float = DEFAULT_HEAD_WRONG,
    base_wrong_at_most: float = DEFAULT_BASE_WRONG,
) -> tuple[dict[str, Any], Path]:
    """Run and save one comparison without changing the user's checkout."""
    path = Path(file).expanduser().resolve()
    root = _repository(path)
    _clean(root)
    base_sha, head_sha = _commit(root, base), _commit(root, head)
    relative = path.relative_to(root)
    identifier = identifier or path.stem
    _identifier(identifier)
    destination = Path(output_dir).expanduser().resolve() if output_dir else Path.cwd()
    result_path = destination / f"{identifier}.run_result.json"
    if result_path.exists():
        raise CompareError(f"{result_path} already exists. Give another --id or remove the old result")
    if fault not in FAULT_NAMES:
        raise CompareError(f"unknown fault {fault!r}. Choose from {', '.join(FAULT_NAMES)}")
    _share("--head-wrong-at-least", head_wrong_at_least)
    _share("--base-wrong-at-most", base_wrong_at_most)
    if repeats < 1:
        raise CompareError("--repeats must be at least 1")

    with tempfile.TemporaryDirectory(prefix="plotarmor-compare-") as temporary:
        folder = Path(temporary)
        base_tree: Path | None = None
        try:
            base_tree = _worktree(root, folder / "base", base_sha)
            base_data = _side(base_tree, base_tree / relative, fault, tool, repeats, guard)
        finally:
            if base_tree is not None:
                _remove_worktree(root, base_tree)
        head_tree: Path | None = None
        try:
            head_tree = _worktree(root, folder / "head", head_sha)
            head_data = _side(head_tree, head_tree / relative, fault, tool, repeats, guard)
        finally:
            if head_tree is not None:
                _remove_worktree(root, head_tree)

    selected_tool = base_data["tool"]
    if head_data["tool"] != selected_tool:
        raise CompareError(
            f"the write tool changed between commits: base uses {selected_tool}, head uses {head_data['tool']}"
        )
    base_outcome = _counts(base_data["counts"])
    head_outcome = _counts(head_data["counts"])
    outcome, direction = _decide(
        base_outcome, head_outcome, repeats, head_wrong_at_least, base_wrong_at_most
    )
    record = compare_result.result(
        identifier=identifier,
        scenario=f"{relative}: {fault} in {selected_tool}",
        base=base_sha,
        head=head_sha,
        runs_per_side=repeats,
        criterion={
            "regression": {
                "head_wrong_share_at_least": head_wrong_at_least,
                "base_wrong_share_at_most": base_wrong_at_most,
            },
            "improvement": {
                "base_wrong_share_at_least": head_wrong_at_least,
                "head_wrong_share_at_most": base_wrong_at_most,
            },
        },
        base_outcome=base_outcome,
        head_outcome=head_outcome,
        outcome=outcome,
        manual=(
            "No manual review was used. The result is computed from the fake system state and the recorded fault."
        ),
        direction=direction,
        faults=[{"fault": fault, "tool": selected_tool, "on_call": 1, "times": 1}],
        agent_file=str(relative),
        base_runs=base_data["runs"],
        head_runs=head_data["runs"],
    )
    try:
        compare_result.write(result_path, record)
    except OSError as error:
        raise CompareError(f"cannot write {result_path}: {error}") from error
    return record, result_path


def _repository(path: Path) -> Path:
    if not path.is_file():
        raise CompareError(f"{path}: no such agent file")
    try:
        answer = _git(path.parent, "rev-parse", "--show-toplevel")
    except CompareError as error:
        raise CompareError(f"{path}: the agent file is not in a Git repository") from error
    root = Path(answer).resolve()
    try:
        path.relative_to(root)
    except ValueError as error:
        raise CompareError(f"{path}: the agent file is outside the repository") from error
    return root


def _clean(root: Path) -> None:
    status = _git(root, "status", "--porcelain", "--untracked-files=all")
    if status:
        raise CompareError(f"{root} is dirty. Commit or stash changes before compare")


def _commit(root: Path, value: str) -> str:
    if not _SHA.fullmatch(value):
        raise CompareError(f"{value!r} is not a full 40-character commit")
    try:
        found = _git(root, "rev-parse", "--verify", f"{value}^{{commit}}")
    except CompareError as error:
        raise CompareError(f"commit {value} does not exist in {root}") from error
    if found != value:
        raise CompareError(f"commit {value} does not resolve to itself")
    return value


def _worktree(root: Path, path: Path, commit: str) -> Path:
    try:
        _git(root, "worktree", "add", "--detach", "--quiet", str(path), commit)
    except CompareError as error:
        raise CompareError(f"cannot create temporary worktree for {commit}: {error}") from error
    return path


def _remove_worktree(root: Path, path: Path) -> None:
    try:
        _git(root, "worktree", "remove", "--force", str(path))
    except CompareError:
        pass


def _side(tree: Path, file: Path, fault: str, tool: str | None, repeats: int, guard: bool) -> dict[str, Any]:
    if not file.is_file():
        raise CompareError(f"{file}: the agent file is not in this commit")
    environment = os.environ.copy()
    source = str(tree / "src")
    environment["PYTHONPATH"] = source + (os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else "")
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                _CHILD,
                str(file),
                fault,
                tool or "",
                str(repeats),
                "1" if guard else "0",
            ],
            cwd=tree,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        raise CompareError(f"cannot run the agent in {tree}: {error}") from error
    if completed.returncode != 0:
        detail = " ".join((completed.stderr or completed.stdout).split())
        raise CompareError(f"the agent run stopped in {tree}: {detail or f'exit {completed.returncode}'}")
    try:
        data = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise CompareError(f"the agent run returned invalid evidence in {tree}: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("counts"), dict) or not isinstance(data.get("runs"), list):
        raise CompareError(f"the agent run returned incomplete evidence in {tree}")
    return data


def _counts(data: dict[str, int]) -> dict[str, int]:
    return {
        "right": int(data.get("right", 0)),
        "wrong": int(data.get("wrong", 0)),
        "errors": int(data.get("error", 0)),
        "missing": int(data.get("missing", 0)),
    }


def _decide(
    base: dict[str, int],
    head: dict[str, int],
    repeats: int,
    head_wrong_at_least: float,
    base_wrong_at_most: float,
) -> tuple[str, str]:
    valid_base = base["right"] + base["wrong"]
    valid_head = head["right"] + head["wrong"]
    if valid_base < repeats or valid_head < repeats:
        if valid_base == 0 and valid_head == 0 and not base["errors"] and not head["errors"]:
            return "not_assessed", "no_change"
        return "inconclusive", "no_change"
    base_share, head_share = base["wrong"] / repeats, head["wrong"] / repeats
    if head_share >= head_wrong_at_least and base_share <= base_wrong_at_most:
        return "confirmed", "regression"
    if base_share >= head_wrong_at_least and head_share <= base_wrong_at_most:
        return "confirmed", "improvement"
    return "not_reproduced", "no_change"


def _share(name: str, value: float) -> None:
    if not 0 <= value <= 1:
        raise CompareError(f"{name} must be a share from 0 to 1")


def _identifier(value: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise CompareError("--id must contain only letters, digits, _ or -")


def _git(root: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *arguments], capture_output=True, text=True, check=False
    )
    if completed.returncode:
        detail = " ".join((completed.stderr or completed.stdout).split())
        raise CompareError(detail or f"git {' '.join(arguments)} failed")
    return completed.stdout.strip()
