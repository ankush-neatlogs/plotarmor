"""Starts `run.py` of the benchmark's Tau-Bench in this process, with PlotArmor or a scripted agent.

The suite runner of the benchmark starts one process for each scenario and lets us name the Python
that it uses. `__main__` gives it a small command that ends up here, for the runs without guard too.

One thing differs from the benchmark in both cases. Its trace holds two copies of the whole database for
each call, and it writes the file again after every call: up to 10 GB for one run. Here it is written at
the end. The file is the same, byte for byte.

Environment: ACID_GUARD=1 puts PlotArmor in. ACID_HABIT names a scripted agent. ACID_FLUSH=1 writes the
trace as they do.
"""

from __future__ import annotations

import json
import os
import runpy
import sys
from pathlib import Path
from typing import Any


def main() -> None:
    script, *arguments = sys.argv[1:]
    sys.argv = [script, *arguments]
    sys.path.insert(0, str(Path(script).parent))
    sys.path.insert(1, str(Path(script).parents[1]))  # acid_bench, which their code looks for there
    if os.environ.get("ACID_FLUSH") != "1":
        _write_trace_once()
    if habit := os.environ.get("ACID_HABIT"):
        import tau_bench.agents.tool_calling_agent as loop  # type: ignore[import-not-found]

        from measurements.acid_bench.agents import scripted

        scenario = Path(arguments[arguments.index("--acid-faults-path") + 1])
        loop.completion = scripted(habit, json.loads(scenario.read_text(encoding="utf-8")))
    if os.environ.get("ACID_GUARD") == "1":
        from tau_bench.envs.base import Env  # type: ignore[import-not-found]

        from measurements.acid_bench.guard import install

        install(Env)
    runpy.run_path(script, run_name="__main__")


def _write_trace_once() -> None:
    from acid_bench.trace import TraceWriter  # type: ignore[import-not-found]

    begin = TraceWriter.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        begin(self, *args, **{**kwargs, "auto_flush": False})

    TraceWriter.__init__ = init


if __name__ == "__main__":
    main()
