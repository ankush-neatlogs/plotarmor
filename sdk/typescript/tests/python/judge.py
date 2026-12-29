"""Do in Python what same_verdict.test.ts did in TypeScript, and check both records.

It reads the scenarios from stdin, takes the TypeScript records from the folder in argv, and prints for
each scenario what was recorded and what the check says about it: once for each language.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from plotarmor.cli.records import DirectoryEvents
from plotarmor.interfaces import ToolError, ToolTimeout
from plotarmor.runtime import Armor

SAYS = {"create_refund": "I refunded {amount} for {order_id}."}


class Desk:
    """The same fake system and agent as `Desk` in desk.ts."""

    def __init__(self, armor: Armor, scenario: dict[str, Any], tools: dict[str, Any]) -> None:
        self.refunds = [dict(refund) for refund in scenario.get("there", [])]
        self.armor, self.scenario = armor, scenario
        self.look_up = armor.tool(self._look_up, **tools["look_up"])
        settings = dict(tools["create_refund"], **scenario.get("tool", {}))
        if scenario.get("read_back", True):
            settings["read_back"] = self._find
        self.refund = armor.tool(self._refund, **settings)
        self.how = ""

    def _look_up(self, order_id: str) -> Any:
        return {"order_id": order_id, "paid": 50, "api_key": "synthetic"}

    def _refund(self, order_id: str, amount: int, key: str | None = None, note: str | None = None) -> Any:
        if self.how == "declined":
            raise ToolError("declined", "The card was declined.")
        made = next((r for r in self.refunds if key is not None and r.get("key") == key), None)
        if made is None:
            made = {"refund_id": f"refund-{len(self.refunds) + 1}", "order_id": order_id, "amount": amount}
            if key is not None:
                made["key"] = key
            self.refunds.append(made)
        if self.how == "lost":
            raise ToolTimeout("no response")
        return {k: v for k, v in made.items() if k != "key"}

    def _find(self, identity: Any) -> list[dict[str, Any]]:
        if self.how == "blind":
            raise OSError("the ledger does not answer")
        return [dict(refund) for refund in self.refunds if refund["order_id"] == identity["order_id"]]

    def _step(self, step: dict[str, Any]) -> None:
        self.how = step.get("how", "")
        try:
            (self.refund if step["tool"] == "create_refund" else self.look_up)(**step["arguments"])
        except ToolError:
            pass
        self.how = ""

    def run(self) -> str:
        with self.armor.run(task_id=self.scenario.get("task_id"), requests=self.scenario.get("requests")) as run:
            run.message("Please refund order-1.")
            for step in self.scenario["steps"]:
                if step.get("by") == "sub-agent":
                    with self.armor.run():
                        self._step(step)
                else:
                    self._step(step)
            run.usage("scripted-1", input_tokens=100, output_tokens=20, cost_usd=0.0011)
            run.final(self.scenario["says"])
        self.how = self.scenario.get("after", "")
        run.read_effects()
        return run.id


def judged(armor: Armor, run_id: str) -> dict[str, Any]:
    report = armor.check(run_id, says=SAYS, max_cost_usd=0.05, tool_cost_usd=0)
    return {
        "verdict": report.verdict.value,
        "answers": [[a.check, a.tool, a.status.value, a.required, a.text, a.why] for a in report.answers],
        "events": [event.to_dict() for event in armor.read(run_id)],
    }


def main() -> None:
    given = json.load(sys.stdin)
    recorded = Armor("desk-agent", "1", events=DirectoryEvents(sys.argv[1]))
    out = []
    with tempfile.TemporaryDirectory() as folder:
        for scenario in given["scenarios"]:
            armor = Armor(
                "desk-agent", "1", events=Path(folder) / f"{scenario['name']}.db",
                plane=scenario.get("plane", "build"), synthetic=True,
            )  # fmt: skip
            run_id = Desk(armor, scenario, given["tools"]).run()
            out.append({"typescript": judged(recorded, scenario["run_id"]), "python": judged(armor, run_id)})
            armor.events.close()  # type: ignore[attr-defined]
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
