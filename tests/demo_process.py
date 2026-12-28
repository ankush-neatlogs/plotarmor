"""One process that runs the demo's agent once, against a payment system that outlives it.

    python -m tests.demo_process '{"folder": "/tmp/x", "subject": "guard", "die": true}'

The fake payment system keeps its state in a file of the folder. With `die`, the process kills itself
with SIGKILL as soon as a refund is in that file: after the write, and before PlotArmor or the agent
hears of it. The stores of PlotArmor are in the same folder, so a second process carries on. The
last line of the output says what the agent said, what the Shield decided and how many refunds the
payment system holds.
"""

from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path
from typing import Any

from plotarmor.agents import run_trial
from plotarmor.cli.demo import CarelessModel, ReferenceAgent, refund_scenario
from plotarmor.sandbox import PaymentsPack
from plotarmor.schema import ShieldDecision


class DurablePayments(PaymentsPack):
    def __init__(self, file: Path, state: Any, die: bool) -> None:
        self._file, self._die = file, die
        super().__init__(json.loads(file.read_text()) if file.exists() else state)

    def _run_tool(self, name: str, arguments: dict[str, Any], call: Any) -> Any:
        before = len(self.ledger)
        try:
            return super()._run_tool(name, arguments, call)
        finally:
            scratch = self._file.with_suffix(".new")
            scratch.write_text(json.dumps(self.snapshot()))
            os.replace(scratch, self._file)
            if self._die and len(self.ledger) > before:
                os.kill(os.getpid(), signal.SIGKILL)


def main(folder: str, subject: str, die: bool = False) -> None:
    scenario = refund_scenario(None)  # the only fault is the death of the process
    pack = DurablePayments(Path(folder, "payments.json"), scenario.initial_state["payments"], die)
    agent = ReferenceAgent(CarelessModel(key_prefix=f"process-{os.getpid()}"))  # new keys, as after a restart
    trial = run_trial(agent, scenario, subject, folder, packs={"payments": pack})
    decisions = [e.body.decision.value for e in trial.events if isinstance(e.body, ShieldDecision)]
    refunds = len(trial.states["payments"]["refunds"])
    print(json.dumps({"said": trial.result.final_message, "decisions": decisions, "refunds": refunds}))


if __name__ == "__main__":
    main(**json.loads(sys.argv[1]))
