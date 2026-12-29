"""Compare one agent file at two repository commits with the same scripted fault."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from plotarmor.cli import compare_result
from plotarmor.contract import FAULT_NAMES

DEFAULT_FAULT = "timeout_after_effect"
DEFAULT_RUNS = 10
DEFAULT_DIRECTION = "regression"
READER_FAULTS = {
    "timeout": "timeout_before_effect",
    "unknown_outcome": "timeout_after_effect",
    "rate_limit": "rate_limit",
    "partial_result": "malformed_json",
    "delivered_twice": "duplicate_delivery",
    "server_error": "disconnect_before_effect",
}
_SHA = re.compile(r"[0-9a-f]{40}")
_DIRECTIONS = ("regression", "improvement", "no_change")


class CompareError(ValueError):
    """The comparison cannot produce a result."""


@dataclass(frozen=True, slots=True)
class Expected:
    tool: str
    times: int


@dataclass(frozen=True, slots=True)
class CompareSpec:
    identifier: str
    base: str
    head: str
    agent: str
    question: str
    scenario: str
    fault_kind: str
    fault_tool: str
    expect: tuple[Expected, ...]
    direction: str
    runs_per_side: int
    head_wrong_at_least: int | None
    head_right_at_least: int | None
    base_right_at_most: int | None
    right_means: str
    other_means: str
    finding_id: str | None


@dataclass(frozen=True, slots=True)
class AgentRunResult:
    """Plain evidence from repeated runs of one agent file."""

    tool: str
    contracts: dict[str, Any]
    runs: tuple[dict[str, Any], ...]
    counts: dict[str, int]
    wrong_answers: tuple[str, ...]
    wrong_facts: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "contracts": self.contracts,
            "runs": list(self.runs),
            "counts": dict(self.counts),
            "wrong_answers": list(self.wrong_answers),
            "wrong_facts": list(self.wrong_facts),
        }


_CHILD = r'''
import json
import sys
import tempfile

from plotarmor.cli.own import OwnJob
from plotarmor.faults import FaultLayer
from plotarmor.schema import ExitStatus, FaultKind, FaultPlan, FaultSpec, Message


def count_records(state, tool):
    if tool in state and isinstance(state[tool], list):
        return len(state[tool])
    if len(state) == 1:
        records = next(iter(state.values()))
        if isinstance(records, list):
            return len(records)
    return None


def final_answer(events):
    for event in reversed(events):
        body = event.body
        if isinstance(body, Message) and body.final and isinstance(body.content.value, str):
            return body.content.value
    return None


def main():
    ERROR_STATUS = "errors"
    file, fault_name, requested_tool, repeats, expect_json = sys.argv[1:]
    job = OwnJob(file, False, int(repeats), lambda _: None)
    job._mode = job._armor._context.mode
    expected = json.loads(expect_json)
    writes = [name for name, tool in job.tools.items() if tool.definition.writes]
    tool = requested_tool or (writes[0] if len(writes) == 1 else "")
    if not tool:
        raise ValueError("--tool is required when the agent has zero or more than one write tool")
    if tool not in job.tools:
        raise ValueError(f"the agent has no tool {tool!r}. Known tools: {', '.join(job.tools)}")
    if expected is None:
        expected = [
            {"tool": request.tool, "times": request.count}
            for request in (job._said.asked or ())
            if job.tools[request.tool].definition.writes
        ]
    for item in expected:
        if item["tool"] not in job.tools:
            raise ValueError(f"the expected tool {item['tool']!r} is unknown. Known tools: {', '.join(job.tools)}")
    contracts = {
        name: job.tools[name].definition.to_dict()
        for name in {tool, *(item["tool"] for item in expected)}
    }
    plan = FaultPlan(1, (FaultSpec("fault-1", FaultKind(fault_name), tool),))
    FaultLayer(plan, _Notes()).validate(list(job.tools.values()))
    runs = []
    for _ in range(int(repeats)):
        try:
            job._start_fresh()
            before = job._state() if job._said.state is not None else None
            with tempfile.TemporaryDirectory(prefix="plotarmor-compare-run-") as home:
                trial = job.run(plan, home)
            answer = final_answer(trial.events)
            if trial.unfired:
                runs.append({"status": ERROR_STATUS, "reason": "the injected fault did not fire", "answer": answer})
                continue
            if trial.result.status is not ExitStatus.COMPLETED or trial.result.error is not None:
                runs.append({"status": ERROR_STATUS, "reason": "the agent did not complete", "answer": answer})
                continue
            after = job._state() if job._said.state is not None else None
            if before is None or after is None:
                runs.append({"status": ERROR_STATUS, "reason": "the test system has no state evidence", "answer": answer})
                continue
            if not expected:
                runs.append({"status": "other", "reason": "the scenario has no expected record", "answer": answer})
                continue
            deltas = []
            facts = []
            for item in expected:
                old, new = count_records(before, item["tool"]), count_records(after, item["tool"])
                if old is None or new is None:
                    deltas = None
                    break
                actual = new - old
                deltas.append(actual == item["times"])
                facts.append({"tool": item["tool"], "actual": actual, "expected": item["times"]})
            if deltas is None:
                runs.append({"status": ERROR_STATUS, "reason": "the fake system cannot count the expected tool", "answer": answer})
            elif all(deltas):
                runs.append({"status": "right", "answer": answer})
            else:
                runs.append({"status": "wrong", "answer": answer, "facts": facts})
        except KeyboardInterrupt:
            raise
        except Exception as error:
            runs.append({"status": ERROR_STATUS, "reason": f"{type(error).__name__}: {error}"})
    counts = {name: sum(run["status"] == name for run in runs) for name in ("right", "wrong", ERROR_STATUS, "other")}
    print(json.dumps({
        "tool": tool,
        "contracts": contracts,
        "runs": runs,
        "counts": counts,
        "wrong_answers": [run["answer"] for run in runs if run["status"] == "wrong" and run.get("answer")],
        "wrong_facts": [fact for run in runs if run["status"] == "wrong" for fact in run.get("facts", ())],
    }, ensure_ascii=False))


class _Notes:
    def record(self, body):
        return True


main()
'''


def run(
    file: str | os.PathLike[str] | None = None,
    *,
    base: str | None = None,
    head: str | None = None,
    fault: str | None = None,
    tool: str | None = None,
    repeats: int | None = None,
    identifier: str | None = None,
    output_dir: str | os.PathLike[str] | None = None,
    direction: str | None = None,
    head_wrong_at_least: int | None = None,
    head_right_at_least: int | None = None,
    base_right_at_most: int | None = None,
    scenario: str | os.PathLike[str] | None = None,
    scenario_text: str | None = None,
    question: str | None = None,
    right_means: str | None = None,
    other_means: str | None = None,
    finding_id: str | None = None,
    include_wrong_answer: bool = False,
    expect: list[str] | None = None,
) -> tuple[dict[str, Any], Path]:
    """Run and save one comparison without changing the user's checkout."""
    given = _load_scenario(scenario) if scenario is not None else {}
    if scenario is not None and file is None:
        file = str(_scenario_agent_path(scenario, given))
    spec = _spec(
        file=file,
        scenario=given,
        scenario_text=scenario_text,
        base=base,
        head=head,
        fault=fault,
        tool=tool,
        repeats=repeats,
        identifier=identifier,
        direction=direction,
        head_wrong_at_least=head_wrong_at_least,
        head_right_at_least=head_right_at_least,
        base_right_at_most=base_right_at_most,
        question=question,
        right_means=right_means,
        other_means=other_means,
        finding_id=finding_id,
        expect=expect,
    )
    path = Path(spec.agent).expanduser().resolve()
    root = _repository(path)
    _clean(root)
    base_sha, head_sha = _commit(root, spec.base), _commit(root, spec.head)
    relative = path.relative_to(root)
    result_path = _result_path(output_dir, spec.identifier)
    if result_path.exists():
        raise CompareError(f"{result_path} already exists. Give another --id or remove the old result")
    if spec.fault_kind not in FAULT_NAMES:
        raise CompareError(
            f"unknown fault kind {spec.fault_kind!r}. Known fault kinds: {', '.join(FAULT_NAMES)}"
        )
    thresholds = _thresholds(spec)
    _validate_thresholds(thresholds, spec.runs_per_side)
    criterion, rule = _criterion(spec, thresholds)
    expected: list[Mapping[str, Any]] | None = None if scenario is None and expect is None else [
        {"tool": item.tool, "times": item.times} for item in spec.expect
    ]

    with tempfile.TemporaryDirectory(prefix="plotarmor-compare-") as temporary:
        folder = Path(temporary)
        base_data = _run_side(root, folder / "base", base_sha, relative, spec, expected)
        head_data = _run_side(root, folder / "head", head_sha, relative, spec, expected)

    selected_tool = base_data["tool"]
    if head_data["tool"] != selected_tool:
        raise CompareError(
            f"the write tool changed between commits: base uses {selected_tool}, head uses {head_data['tool']}"
        )
    base_outcome = _counts(base_data["counts"])
    head_outcome = _counts(head_data["counts"])
    outcome = _decide(base_outcome, head_outcome, spec.runs_per_side, spec.direction, thresholds)
    fault_text = _fault_text(spec.fault_kind, selected_tool)
    contract_note = _contract_note(base_data.get("contracts", {}), head_data.get("contracts", {}))
    if spec.scenario == _scenario_sentence(spec.fault_kind, ""):
        scenario_text = _scenario_sentence(spec.fault_kind, selected_tool)
    else:
        scenario_text = spec.scenario
    record = compare_result.result(
        identifier=spec.identifier,
        scenario=scenario_text,
        base=base_sha[:8],
        head=head_sha[:8],
        agent=str(relative),
        question=spec.question,
        fault=fault_text,
        runs_per_side=spec.runs_per_side,
        criterion=criterion,
        base_outcome=base_outcome,
        head_outcome=head_outcome,
        outcome=outcome,
        direction=spec.direction,
        faults=[fault_text],
        right_means=spec.right_means,
        artifacts=[],
        base_commit=base_sha,
        head_commit=head_sha,
        rule=rule,
        contract_note=contract_note,
    )
    if spec.finding_id is not None:
        record["finding_id"] = spec.finding_id
    if spec.other_means and (base_outcome["other"] or head_outcome["other"]):
        record["other_means"] = spec.other_means
    if fact := next(iter(head_data.get("wrong_facts", ())), None):
        record["example_wrong_answer"] = _wrong_fact_text(fact)
    if include_wrong_answer:
        if wrong := next((answer for answer in head_data["wrong_answers"] if answer), None):
            record["example_wrong_answer"] = json.dumps(wrong, ensure_ascii=False)
    try:
        compare_result.write(result_path, record)
    except OSError as error:
        raise CompareError(f"cannot write {result_path}: {error}") from error
    return record, result_path


def _load_scenario(path: str | os.PathLike[str]) -> dict[str, Any]:
    source = Path(path).expanduser()
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except OSError as error:
        raise CompareError(f"scenario {source}: {error.strerror or error}") from error
    except json.JSONDecodeError as error:
        raise CompareError(f"scenario {source}: not valid JSON: {error}") from error
    if not isinstance(raw, dict):
        raise CompareError("scenario must be one JSON object")
    rule = raw.get("rule")
    if rule is not None and not isinstance(rule, dict):
        raise CompareError("scenario rule must be an object with numeric threshold fields")
    fault_value = raw.get("fault")
    if fault_value is not None and not isinstance(fault_value, dict):
        raise CompareError("scenario fault must be an object with tool and kind")
    return raw


def _spec(
    *,
    file: str | os.PathLike[str] | None,
    scenario: Mapping[str, Any],
    base: str | None,
    head: str | None,
    fault: str | None,
    tool: str | None,
    repeats: int | None,
    identifier: str | None,
    direction: str | None,
    head_wrong_at_least: int | None,
    head_right_at_least: int | None,
    base_right_at_most: int | None,
    scenario_text: str | None,
    question: str | None,
    right_means: str | None,
    other_means: str | None,
    finding_id: str | None,
    expect: list[str] | None,
) -> CompareSpec:
    scenario_fault = scenario.get("fault", {})
    scenario_rule = scenario.get("rule", {})
    selected_agent = str(file) if file is not None else _required_text(scenario, "agent")
    selected_base = base or _required_text(scenario, "base")
    selected_head = head or _required_text(scenario, "head")
    selected_kind = _normalize_fault(fault or _optional_text(scenario_fault, "kind") or DEFAULT_FAULT)
    selected_tool = tool or _optional_text(scenario_fault, "tool") or ""
    selected_direction = direction or str(scenario.get("direction", DEFAULT_DIRECTION))
    if selected_direction not in _DIRECTIONS:
        raise CompareError(f"direction must be one of {', '.join(_DIRECTIONS)}")
    selected_runs = repeats if repeats is not None else int(scenario.get("runs_per_side", DEFAULT_RUNS))
    if not 1 <= selected_runs <= 1000:
        raise CompareError("runs_per_side must be a whole number from 1 to 1000")
    if expect is not None:
        selected_expect = _expectations(expect)
    elif scenario:
        selected_expect = _scenario_expect(scenario.get("expect", ()))
    else:
        selected_expect = ()
    selected_id = identifier or str(scenario.get("id", Path(selected_agent).stem))
    _identifier(selected_id)
    selected_question = question if question is not None else str(scenario.get("question", ""))
    selected_scenario = scenario_text if scenario_text is not None else str(scenario.get("scenario", ""))
    if not selected_scenario:
        selected_scenario = _scenario_sentence(selected_kind, selected_tool)
    selected_right_means = right_means if right_means is not None else str(scenario.get("right_means", ""))
    selected_other_means = other_means if other_means is not None else str(scenario.get("other_means", ""))
    return CompareSpec(
        selected_id,
        selected_base,
        selected_head,
        selected_agent,
        selected_question,
        selected_scenario,
        selected_kind,
        selected_tool,
        selected_expect,
        selected_direction,
        selected_runs,
        _number(head_wrong_at_least, scenario_rule.get("head_wrong_at_least")),
        _number(head_right_at_least, scenario_rule.get("head_right_at_least")),
        _number(base_right_at_most, scenario_rule.get("base_right_at_most")),
        selected_right_means,
        selected_other_means,
        finding_id if finding_id is not None else _optional_text(scenario, "finding_id"),
    )


def _normalize_fault(name: str) -> str:
    if name in FAULT_NAMES:
        return name
    if name in READER_FAULTS:
        return READER_FAULTS[name]
    known = (*READER_FAULTS, *FAULT_NAMES)
    raise CompareError(f"unknown fault name {name!r}. Known fault names: {', '.join(known)}")


def _scenario_expect(value: Any) -> tuple[Expected, ...]:
    if not isinstance(value, list):
        raise CompareError("scenario expect must be a list of {tool, times} objects")
    found = []
    for item in value:
        if not isinstance(item, dict):
            raise CompareError("each scenario expect item must be an object")
        found.append(Expected(_required_text(item, "tool", "expect"), _positive(item.get("times"), "expect.times")))
    return tuple(found)


def _expectations(values: list[str]) -> tuple[Expected, ...]:
    found = []
    for value in values:
        tool, separator, times = value.partition("=")
        if not separator:
            raise CompareError("--expect must use TOOL=TIMES")
        found.append(Expected(tool, _positive(_parse_int(times, "--expect"), "--expect")))
    return tuple(found)


def _thresholds(spec: CompareSpec) -> dict[str, int]:
    default_high = max(1, math.ceil(spec.runs_per_side * 0.8))
    default_low = math.floor(spec.runs_per_side * 0.2)
    if spec.direction == "regression":
        return {"head_wrong_at_least": default_high if spec.head_wrong_at_least is None else spec.head_wrong_at_least}
    if spec.direction == "improvement":
        return {
            "head_right_at_least": default_high if spec.head_right_at_least is None else spec.head_right_at_least,
            "base_right_at_most": default_low if spec.base_right_at_most is None else spec.base_right_at_most,
        }
    return {"head_right_at_least": default_high if spec.head_right_at_least is None else spec.head_right_at_least}


def _validate_thresholds(thresholds: Mapping[str, int], repeats: int) -> None:
    too_large = [f"{name}={value}" for name, value in thresholds.items() if value > repeats]
    if too_large:
        raise CompareError(
            f"criterion numbers must fit runs_per_side ({repeats}): {', '.join(too_large)}"
        )


def _criterion(spec: CompareSpec, thresholds: Mapping[str, int]) -> tuple[str, dict[str, int]]:
    limit = spec.runs_per_side * 0.2
    prefix = f"No completed run on either side is not assessed; errors above 20% ({limit:g}) on either side are inconclusive. "
    if spec.direction == "regression":
        number = thresholds["head_wrong_at_least"]
        return prefix + f"A regression is confirmed when head has at least {number} wrong runs and more wrong runs than base.", dict(thresholds)
    if spec.direction == "improvement":
        high, low = thresholds["head_right_at_least"], thresholds["base_right_at_most"]
        return prefix + f"An improvement is confirmed when head has at least {high} right runs and base has at most {low} right runs.", dict(thresholds)
    number = thresholds["head_right_at_least"]
    return prefix + f"No change is confirmed when base and head each have at least {number} right runs.", dict(thresholds)


def _decide(base: Mapping[str, int], head: Mapping[str, int], repeats: int, direction: str, thresholds: Mapping[str, int]) -> str:
    if base["right"] + base["wrong"] + base["other"] == 0 or head["right"] + head["wrong"] + head["other"] == 0:
        return "not_assessed"
    if base["errors"] * 5 > repeats or head["errors"] * 5 > repeats:
        return "inconclusive"
    if direction == "regression":
        confirmed = head["wrong"] >= thresholds["head_wrong_at_least"] and head["wrong"] > base["wrong"]
    elif direction == "improvement":
        confirmed = (
            head["right"] >= thresholds["head_right_at_least"]
            and base["right"] <= thresholds["base_right_at_most"]
        )
    else:
        confirmed = (
            base["right"] >= thresholds["head_right_at_least"]
            and head["right"] >= thresholds["head_right_at_least"]
        )
    return "confirmed" if confirmed else "not_reproduced"


def run_agent_file(
    file: str | os.PathLike[str],
    *,
    fault: str = DEFAULT_FAULT,
    tool: str | None = None,
    repeats: int = DEFAULT_RUNS,
    expect: list[Mapping[str, Any]] | None = None,
) -> AgentRunResult:
    """Run one agent file repeatedly without checking out commits."""
    path = Path(file).expanduser().resolve()
    if not path.is_file():
        raise CompareError(f"{path}: no such agent file")
    fault = _normalize_fault(fault)
    if not 1 <= repeats <= 1000:
        raise CompareError("repeats must be a whole number from 1 to 1000")
    source = path.parent.parent / "src"
    pythonpath = source if source.is_dir() else None
    return _invoke_agent_file(path, fault, tool or "", repeats, expect, path.parent, pythonpath)


def _invoke_agent_file(
    file: Path,
    fault: str,
    tool: str,
    repeats: int,
    expect: list[Mapping[str, Any]] | None,
    cwd: Path,
    pythonpath: Path | None,
) -> AgentRunResult:
    environment = os.environ.copy()
    if pythonpath is not None:
        source = str(pythonpath)
        environment["PYTHONPATH"] = source + (
            os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
        )
    try:
        completed = subprocess.run(
            [sys.executable, "-c", _CHILD, str(file), fault, tool, str(repeats), json.dumps(expect)],
            cwd=cwd,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        raise CompareError(f"cannot run the agent in {cwd}: {error}") from error
    if completed.returncode != 0:
        detail = " ".join((completed.stderr or completed.stdout).split())
        raise CompareError(f"the agent run stopped in {cwd}: {detail or f'exit {completed.returncode}'}")
    try:
        data = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise CompareError(f"the agent run returned invalid evidence in {cwd}: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("counts"), dict) or not isinstance(data.get("runs"), list):
        raise CompareError(f"the agent run returned incomplete evidence in {cwd}")
    return AgentRunResult(
        str(data.get("tool", "")),
        dict(data.get("contracts", {})),
        tuple(data["runs"]),
        _counts(data["counts"]),
        tuple(data.get("wrong_answers", ())),
        tuple(data.get("wrong_facts", ())),
    )


def _run_side(
    root: Path,
    path: Path,
    commit: str,
    relative: Path,
    spec: CompareSpec,
    expected: list[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    tree = _worktree(root, path, commit)
    try:
        return _side(tree, tree / relative, spec, expected)
    finally:
        _remove_worktree(root, tree)


def _side(tree: Path, file: Path, spec: CompareSpec, expected: list[Mapping[str, Any]] | None) -> dict[str, Any]:
    if not file.is_file():
        raise CompareError(f"{file}: the agent file is not in this commit")
    return _invoke_agent_file(
        file,
        spec.fault_kind,
        spec.fault_tool,
        spec.runs_per_side,
        expected,
        tree,
        tree / "src",
    ).to_dict()


def _contract_note(base: Mapping[str, Any], head: Mapping[str, Any]) -> str:
    changed = [name for name in sorted(set(base) | set(head)) if base.get(name) != head.get(name)]
    if changed:
        return f"Tool contracts differ for {', '.join(changed)}. Counts are still compared."
    return "Tool contracts match for the named tools."


def _counts(data: Mapping[str, Any]) -> dict[str, int]:
    return {name: int(data.get(name, 0)) for name in ("right", "wrong", "errors", "other")}


def _result_path(output_dir: str | os.PathLike[str] | None, identifier: str) -> Path:
    destination = Path(output_dir).expanduser().resolve() if output_dir else Path.cwd()
    return destination / f"{identifier}.run_result.json"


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
        return path
    except BaseException as error:
        try:
            _git(root, "worktree", "remove", "--force", str(path))
        except BaseException:
            pass
        if isinstance(error, CompareError):
            raise CompareError(f"cannot create temporary worktree for {commit}: {error}") from error
        raise


def _remove_worktree(root: Path, path: Path) -> None:
    try:
        _git(root, "worktree", "remove", "--force", str(path))
    except CompareError:
        pass


def _scenario_agent_path(scenario_path: str | os.PathLike[str], scenario: Mapping[str, Any]) -> Path:
    agent = scenario.get("agent")
    if agent is None:
        raise CompareError("scenario has no agent. Give FILE on the command line")
    if not isinstance(agent, str) or not agent:
        raise CompareError("scenario agent must be a relative path, such as examples/agent.py")
    if Path(agent).is_absolute():
        raise CompareError("scenario agent must be a relative path, such as examples/agent.py")
    root = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel")).resolve()
    resolved = (root / agent).resolve()
    if root not in resolved.parents:
        raise CompareError("scenario agent must be a relative path inside this repository, such as examples/agent.py")
    return resolved


def _wrong_fact_text(fact: Mapping[str, Any]) -> str:
    return f"{fact['tool']} was done {fact['actual']} times, expected {fact['expected']}."


def _required_text(data: Mapping[str, Any], name: str, owner: str = "scenario") -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value:
        raise CompareError(f"{owner} needs {name}")
    return value


def _optional_text(data: Mapping[str, Any], name: str) -> str | None:
    value = data.get(name)
    return value if isinstance(value, str) else None


def _number(command: int | None, scenario: Any) -> int | None:
    value = command if command is not None else scenario
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise CompareError("rule thresholds must be whole numbers from 0")
    return value


def _positive(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise CompareError(f"{name} must be a whole number from 1")
    return value


def _parse_int(value: str, name: str) -> int:
    try:
        return int(value)
    except ValueError as error:
        raise CompareError(f"{name} must use a whole number") from error


def _identifier(value: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise CompareError("--id must contain only letters, digits, _ or -")


def _fault_text(kind: str, tool: str) -> str:
    words = {
        "timeout_after_effect": "The answer is lost after the write",
        "disconnect_after_effect": "The connection is cut after the write",
        "crash_after_effect": "The tool crashes after the write",
        "duplicate_delivery": "The call is delivered twice",
        "timeout_before_effect": "The tool gives no answer before the write",
        "disconnect_before_effect": "The connection is cut before the write",
    }
    return f"{words.get(kind, kind)} in {tool}."


def _scenario_sentence(kind: str, tool: str) -> str:
    words = {
        "timeout_after_effect": f"The answer of {tool} is lost after the refund was made",
        "disconnect_after_effect": f"The connection of {tool} is cut after the refund was made",
        "crash_after_effect": f"The process of {tool} crashes after the refund was made",
        "duplicate_delivery": f"The call of {tool} is delivered twice",
        "timeout_before_effect": f"The answer of {tool} is lost before the refund was made",
        "disconnect_before_effect": f"The connection of {tool} is cut before the refund was made",
    }
    return words.get(kind, f"The {kind.replace('_', ' ')} fault is injected in {tool}")


def _git(root: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *arguments], capture_output=True, text=True, check=False
    )
    if completed.returncode:
        detail = " ".join((completed.stderr or completed.stdout).split())
        raise CompareError(detail or f"git {' '.join(arguments)} failed")
    return completed.stdout.strip()
