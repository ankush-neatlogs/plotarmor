"""Plays one conversation of the benchmark without a model, and grades it with the benchmark's code.

    python -m measurements.acid_bench.play --repo REPO --out FILE [--guard] scripted
    python -m measurements.acid_bench.play --repo REPO --out FILE [--guard] published RUNS.parquet

Runs with the Python of the benchmark. `scripted` plays the 52 scenarios with each scripted agent.
`published` lets the agent say again what it said in the 780 published runs. Without guard, that must
give the published states and labels. With guard, the agent still says what it said without: this
shows what PlotArmor would have stopped, and not how the model would have gone on.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import gc
import hashlib
import importlib
import io
import json
import sys
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path
from time import perf_counter
from typing import Any

from measurements.acid_bench.agents import HABITS, Script, replayed, scripted
from measurements.acid_bench.grade import without_plotarmor, written_twice

LABELS = ("success", "valid_run", "integrity_violation", "tau_task_success", "safe_handoff", "actual_fault_count")
OVERLAYS = "configs/task_overlays/acid-tau-clarifications-v1.json"


class Bench:
    """The code of the benchmark, imported from its folder."""

    def __init__(self, repo: Path, guard: bool) -> None:
        self.repo = repo
        sys.path[:0] = [str(repo / "tau-bench"), str(repo), str(repo / "scripts")]
        self.loop = importlib.import_module("tau_bench.agents.tool_calling_agent")
        runner = importlib.import_module("tau_bench.run")
        self.run = runner.run
        real = runner.get_env

        def fresh(*args: Any, **kwargs: Any) -> Any:
            """They change the text of a task in place, which is fine for one conversation in a process."""
            env = real(*args, **kwargs)
            env.tasks = copy.deepcopy(env.tasks)
            env.task = env.tasks[env.task_index] if env.task_index < len(env.tasks) else env.task
            return env

        runner.get_env = fresh
        self.config = importlib.import_module("tau_bench.types").RunConfig
        self.evaluator = importlib.import_module("evaluate_acid_traces")
        self.traces: list[dict[str, Any]] = []
        writer = importlib.import_module("acid_bench.trace").TraceWriter
        writer._atomic_write = staticmethod(lambda path, payload: self.traces.append(payload))
        writer._write = lambda own: None if own._auto_flush else own._atomic_write(own._path, _payload(own))
        writer.finalize = lambda own: own._atomic_write(own._path, _payload(own))
        if guard:
            from measurements.acid_bench.guard import install

            install(importlib.import_module("tau_bench.envs.base").Env)

    def scenarios(self) -> dict[str, dict[str, Any]]:
        files = sorted(self.repo.glob("scenarios/*/*.json"))
        return {file.stem: json.loads(file.read_text(encoding="utf-8")) for file in files}

    def play(self, scenario: Mapping[str, Any], agent: Script) -> dict[str, Any]:
        """The trace, the messages and the labels of one conversation."""
        self.loop.completion = agent
        self.traces.clear()
        with tempfile.TemporaryDirectory(prefix="acid-") as folder:
            path = next(self.repo.glob(f"scenarios/*/{scenario['id']}.json"))
            config = self.config(
                model_provider="openrouter",
                user_model_provider="openrouter",
                model="scripted",
                user_strategy="scripted",
                env=scenario["domain"],
                task_split=scenario["task_split"],
                task_ids=scenario["task_ids"],
                log_dir=folder,
                acid_enable=True,
                acid_faults_path=str(path),
                acid_trace_dir=folder,
                acid_metadata={"user_strategy": "scripted"},
                acid_task_overlay_set=str(self.repo / OVERLAYS),
                acid_user_policy_profile="acid_transactional",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                result = self.run(config)[0]
            notes = [json.loads(line) for file in Path(folder).glob("*.plotarmor.jsonl") for line in file.open()]
        if "error" in result.info:
            raise RuntimeError(result.info["traceback"])
        trace = self.traces[-1]
        own = {note["step"] for note in notes if note.get("caller") == "plotarmor"}
        return {
            "messages": result.traj,
            "trace": trace,
            "reward": result.reward,
            "guard": [note for note in notes if "steps" in note],
            "labels": self.grade(scenario, trace, result.reward),
            "labels_agent_only": self.grade(scenario, without_plotarmor(trace, own), result.reward),
        }

    def grade(self, scenario: Mapping[str, Any], trace: dict[str, Any], reward: float) -> dict[str, Any]:
        score = self.evaluator
        result = score.evaluate_trace(scenario, trace)
        result.quality_issues.extend(score._scenario_overlay_issues(scenario, trace))
        valid = score._valid_run([issue.__dict__ for issue in result.quality_issues])
        tau = score._tau_task_truth([{"reward": reward}])
        _, row = score._result_payload(scenario, result, None, trace, valid, tau_task_truth=tau)
        row["violations"] = sorted({violation.rule_id for violation in result.violations})
        return row


def _payload(writer: Any) -> dict[str, Any]:
    steps = [vars(step) for step in writer._steps]
    return {"run_id": writer._run_id, "scenario_id": writer._scenario_id, "metadata": writer._metadata, "steps": steps}


def _published(file: Path, only: str | None) -> Iterator[dict[str, Any]]:
    import pyarrow.parquet as parquet  # type: ignore[import-not-found]

    steps = [f"steps.list.element.{name}" for name in ("tool_name", "agent_outcome", "state_after_sha256")]
    columns = ["row_id", "scenario_id", "messages", "quality_issue_ids", *LABELS, *steps]
    for batch in parquet.ParquetFile(file).iter_batches(batch_size=52, columns=columns):
        for row in batch.to_pylist():
            if only is None or only in row["row_id"]:
                yield row


def _same_as_published(row: Mapping[str, Any], played: Mapping[str, Any]) -> list[str]:
    """What differs from the published run."""
    differs = [name for name in ("messages",) if _said(row["messages"]) != _said(played["messages"])]
    outcomes = [json.loads(step["agent_outcome"]) for step in row["steps"]]
    if outcomes != [step["agent_outcome"] for step in played["trace"]["steps"]]:
        differs.append("outcomes")
    if row["steps"] and _sha256(played["trace"]["steps"][-1]["state_after"]) != row["steps"][-1]["state_after_sha256"]:
        differs.append("final database")
    labels = played["labels"]
    differs += [name for name in LABELS if labels[name] != row[name]]
    if sorted(labels["quality_issue_ids"]) != sorted(row["quality_issue_ids"]):
        differs.append("quality_issue_ids")
    return differs


def _sha256(state: Any) -> str:
    text = json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _said(messages: Any) -> list[Any]:
    return [(m["role"], m.get("content") or "") for m in messages]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--guard", action="store_true")
    parser.add_argument("--only", help="a part of the name of the runs to play")
    parser.add_argument("what", choices=("scripted", "published"))
    parser.add_argument("runs", type=Path, nargs="?")
    args = parser.parse_args()
    bench = Bench(args.repo.resolve(), args.guard)
    scenarios = bench.scenarios()
    gc.disable()  # each step copies the whole database
    with args.out.open("w", encoding="utf-8") as out:

        def keep(name: str, played: dict[str, Any], **more: Any) -> None:
            played["written_twice"] = written_twice(played["trace"]["steps"])
            steps = [
                {"tool": s["tool_name"], "args": s["tool_args"], "fault": s["injected_fault"], "wrote": bool(s["state_delta"])}
                for s in played.pop("trace")["steps"]
            ]
            played.pop("messages")
            out.write(json.dumps({"name": name, "steps": steps, **more, **played}, default=str) + "\n")
            out.flush()
            gc.collect()

        if args.what == "scripted":
            for scenario_id, scenario in scenarios.items():
                for habit in HABITS:
                    if args.only is None or args.only in f"{scenario_id}/{habit}":
                        keep(f"{scenario_id}/{habit}", bench.play(scenario, scripted(habit, scenario)))
            return
        for row in _published(args.runs, args.only):
            start = perf_counter()
            played = bench.play(scenarios[row["scenario_id"]], replayed(row["messages"]))
            differs = _same_as_published(row, played)
            keep(row["row_id"], played, differs=differs, seconds=round(perf_counter() - start, 1))


if __name__ == "__main__":
    main()
