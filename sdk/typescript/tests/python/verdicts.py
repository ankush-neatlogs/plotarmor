"""Print the verdict on each run whose id is in stdin, from the folder in argv. null: it has no record
that can be read, so there is no verdict. `required` holds the statuses of the checks that PASS needs."""

from __future__ import annotations

import json
import sys

from plotarmor.cli.records import DirectoryEvents
from plotarmor.contract import ContractError
from plotarmor.runtime import Armor
from plotarmor.schema import ToolCall


def main() -> None:
    armor = Armor("desk-agent", "1", events=DirectoryEvents(sys.argv[1]))
    out = []
    for run_id in json.load(sys.stdin):
        try:
            tools = {e.body.tool for e in armor.read(run_id) if isinstance(e.body, ToolCall)}
            says = {"create_refund": "I refunded {amount} for {order_id}."} if "create_refund" in tools else None
            report = armor.check(run_id, says=says, max_cost_usd=1, tool_cost_usd=0)
        except (LookupError, ContractError):
            out.append(None)
            continue
        required = {a.check if a.tool is None else f"{a.check} {a.tool}": a.status for a in report.answers if a.required}
        out.append({"verdict": report.verdict, "required": required, "gaps": [a.why for a in report.answers if a.why]})
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
