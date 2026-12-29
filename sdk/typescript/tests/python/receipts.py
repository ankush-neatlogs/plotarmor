"""Close a window over runs that were recorded in TypeScript: which are due, and what their receipts say.

With `forget`, the receipts of one run that was due are left out, as if somebody had lost them."""

from __future__ import annotations

import json
import sys

from plotarmor.cli.records import DirectoryEvents
from plotarmor.receipts import DEFAULT_RULES, check_messages, report
from plotarmor.runtime import Armor, to_run
from plotarmor.schema import RunEnded, SamplingRule, ToolCall


def main() -> None:
    given = json.load(sys.stdin)
    armor = Armor("desk-agent", "1", events=DirectoryEvents(sys.argv[1]))
    events = {run_id: armor.read(run_id) for run_id in given["runs"]}
    risky = {
        run_id for run_id, mine in events.items()
        if any(isinstance(e.body, ToolCall) and e.body.tool in given["high_risk_tools"] for e in mine)
    }  # fmt: skip
    sample = SamplingRule.from_dict(given["rule"]).sample(events, risky)
    due = [run_id for run_id in sample.due if run_id != given.get("forget")]
    pairs = [(to_run(events[run_id], claim_types=["refund_completed"]), events[run_id]) for run_id in due]
    done = report("local", "default", check_messages(pairs, DEFAULT_RULES), sample)
    said = {i: next(e.body.reason for e in mine if isinstance(e.body, RunEnded)) for i, mine in events.items()}
    print(json.dumps({"due": sample.due, "said": said, "report": done.to_dict()}))


if __name__ == "__main__":
    main()
