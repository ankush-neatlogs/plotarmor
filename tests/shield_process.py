"""One process of an agent that refunds orders through the Shield. The crash tests start and kill it.

    python -m tests.shield_process '{"folder": "/tmp/x", "call": "call-1", "die": "write:after"}'

`die` names a step at which the process kills itself with SIGKILL, so nothing can be cleaned up. The
steps are in the store, the log and the tool of this test, not in the product. `later_ms` moves the
steady clock of the process, as if it had been started that much later. The last line of the output has
one answer for each order: what the tool gave, or the code of a refusal.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.chain import Chain
from plotarmor.interfaces import FoundEffect, FoundTotal, Invocation, Tool, WriteRefused
from plotarmor.schema import AgentVersion, Job, Mode, OtherWriters, Plane, RunContext, Total
from plotarmor.shield import Shield, SqliteActionStore, rules, sqlite
from tests.test_shield import REFUND, PassThrough


class Process:
    def __init__(
        self, folder: str, call: str = "call-1", die: str = "", later_ms: int = 0, orders: int = 1,
        read_back: bool = True, total: bool = False, job: str = "", start_at: float = 0.0, tool_takes: float = 0.0,
    ) -> None:  # fmt: skip
        self.ledger = Path(folder, "ledger.jsonl")
        self.name, self.die, self.orders, self.tool_takes = call, die, orders, tool_takes
        self.steps: list[str] = []
        steady = sqlite._steady_ms
        mock.patch.object(rules, "START_MS", 50_000).start()  # so a slow machine changes no steps
        mock.patch.object(sqlite, "_steady_ms", lambda: steady() + later_ms).start()
        definition = REFUND if read_back and not total else replace(REFUND, read_back=None)
        self.job = job  # what becomes of the job that this process starts. Blank: the tool starts none
        if job:
            answer = {"type": "object", "required": ["job_id"]}
            definition = replace(REFUND, job=Job("job_id", 1_000), effect_id_field=None, output_schema=answer)
            self.tool = Tool(definition, self.write, self.read_back, job_status=self.job_status)
        elif total:
            shown = Total("refunded", 200, OtherWriters.NONE, step_field="amount_minor")
            definition = replace(definition, total=shown)
            self.tool = Tool(definition, self.write, read_total=self.read_total)
        else:
            self.tool = Tool(definition, self.write, self.read_back if read_back else None)
        self.store = SqliteActionStore(Path(folder, "actions.db"), busy_seconds=30)
        self.chain = Chain(PassThrough(), Shield(Stepping(self, self.store), Stepping(self, self)))
        time.sleep(max(0.0, start_at - time.time()))

    def step(self, name: str) -> None:
        self.steps.append(name)
        if name == self.die:
            os.kill(os.getpid(), signal.SIGKILL)

    def record(self, _: Any) -> bool:
        return True

    # --- The target system: a file with one line for each refund ---

    def refunds(self) -> list[dict[str, Any]]:
        return (
            [json.loads(line) for line in self.ledger.read_text().splitlines()]
            if self.ledger.exists()
            else []
        )

    def write(self, **arguments: Any) -> dict[str, Any]:
        self.step("write:before")
        time.sleep(self.tool_takes)
        refund = {"refund_id": f"refund-{os.getpid()}-{time.monotonic_ns()}", "currency": "USD", **arguments}
        if self.job:
            refund |= {"job_id": refund["refund_id"], "state": self.job}
        file = os.open(self.ledger, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.write(file, json.dumps(refund).encode() + b"\n")
        os.close(file)
        self.step("write:after")
        return refund

    def read_back(self, identity: Any) -> list[FoundEffect]:
        self.step("read_back:before")
        found = [
            FoundEffect(refund["refund_id"], refund, refund)
            for refund in self.refunds()
            if refund["order_id"] == identity["order_id"] and refund.get("state") != "failed"
        ]
        self.step("read_back:after")
        return found

    def job_status(self, job_id: str) -> str:
        self.step("job_status:before")
        [state] = [refund["state"] for refund in self.refunds() if refund["job_id"] == job_id]
        self.step("job_status:after")
        return str(state)

    def read_total(self, _: Any) -> FoundTotal:
        self.step("read_total:before")
        total = sum(refund["amount_minor"] for refund in self.refunds())
        self.step("read_total:after")
        return FoundTotal(total)

    # --- The agent ---

    def refund(self, order: str) -> Any:
        context = RunContext(
            "org-1", "project-1", f"run-{os.getpid()}", AgentVersion("agent", "1"), Plane.BUILD, Mode.GUARD,
            task_id="ticket-1",
        )  # fmt: skip
        arguments = {"order_id": order, "amount_minor": 5_000}
        call = Invocation(context, self.tool, self.name, arguments, lambda: self.write(**arguments))
        try:
            return self.chain.call(call)
        except WriteRefused as refused:
            return refused.code

    def main(self) -> None:
        answers = [self.refund(f"order-{i}") for i in range(self.orders)]
        self.store.close()
        print(json.dumps({"answers": answers, "steps": self.steps}))


class Stepping:
    """The methods of `inner`, with a step before and after each."""

    def __init__(self, process: Process, inner: Any) -> None:
        self.process, self.inner = process, inner

    def __getattr__(self, name: str) -> Any:
        def stepped(*args: Any, **more: Any) -> Any:
            self.process.step(f"{name}:before")
            answer = getattr(self.inner, name)(*args, **more)
            self.process.step(f"{name}:after")
            return answer

        return stepped


if __name__ == "__main__":
    Process(**json.loads(sys.argv[1])).main()
