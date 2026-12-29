"""Starts the suite runner of the benchmark with the Python of the benchmark.

    python -m measurements.acid_bench.suite SETTINGS.json

It uses their `build_jobs` and `run_jobs`. Their `main` is left out for one reason: it asks OpenRouter
for the balance of the account, for which this process has no key.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path


def main() -> None:
    settings = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    repo, out = Path(settings["repo"]), Path(settings["out"])
    sys.path[:0] = [str(repo / "scripts"), str(repo)]
    suite = importlib.import_module("run_tau_suite")
    suite.validate_tau_bench_available()
    suite.install_termination_handlers()
    jobs = suite.build_jobs(
        suite.load_models(out / "models.json"),
        repo / "scenarios",
        out / "logs",
        out / "traces",
        str(out / "python"),
        task_overlay_set=str(repo / settings["overlays"]),
        acid_user_policy_profile="acid_transactional",
        publication_run_id=settings["name"],
        scenario_ids=settings["scenarios"],
    )
    suite.run_jobs(
        jobs,
        suite_workers=settings["workers"],
        resume=True,
        retry_transient=2,
        scenario_timeout_seconds=1800,
        continue_on_error=True,
    )


if __name__ == "__main__":
    main()
