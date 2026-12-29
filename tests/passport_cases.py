"""Two recorded runs of a refund agent in production, which tests/test_service_passports.py sends to the
service. In both the answer of the first refund gets lost and the agent tries again.

- `guarded.json`, the known good case: the Shield answers the second call, and one refund exists.
- `unguarded.json`, the known bad case: PlotArmor only records, and two refunds exist.

The files are evidence and stay as they are, so that every check of them starts from the same events. To
record them again, after a change of the event contract that makes them unreadable:

    .venv/bin/python -m tests.passport_cases
"""

from __future__ import annotations

import json
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from plotarmor.interfaces import FoundEffect, ToolTimeout
from plotarmor.runtime import Armor
from plotarmor.schema import EffectsBefore, Event
from plotarmor.shield import SqliteActionStore
from tests.runtime_support import MemoryEvents

FOLDER = Path(__file__).parent / "passports"
CASES = {"guarded": "guard", "unguarded": "observe"}
ORG, PROJECT = "org-1", "project-1"


def recorded(name: str) -> list[Event]:
    return [Event.from_dict(event) for event in json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8"))]


def record(mode: str, claims: Path) -> list[Event]:
    events, refunds = MemoryEvents(), list[dict[str, Any]]()
    store = SqliteActionStore(claims) if mode == "guard" else None
    armor = Armor(
        "refund-agent", "1", mode=mode, plane="production", organization=ORG, project=PROJECT, events=events,
        actions=store,
    )  # fmt: skip

    def create_refund(order_id: str, amount: int) -> dict[str, Any]:
        refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id, "amount": amount})
        if len(refunds) == 1:
            raise ToolTimeout("no response")
        return dict(refunds[-1])

    def read_back(identity: Any) -> list[FoundEffect]:
        return [FoundEffect(r["refund_id"], r, dict(r)) for r in refunds if r["order_id"] == identity["order_id"]]

    refund = armor.tool(
        create_refund, side_effect="irreversible", identity_fields="order_id", content_fields="amount",
        effect_id_field="refund_id", timeout_ms=100, read_back=read_back,
    )  # fmt: skip
    fields = {"order_id": "order-1", "amount": 50}
    requests = [{"tool": "create_refund", "fields": fields}]
    with armor.run(task_id="ticket-1", requests=requests, read_before=True) as run:
        # In production the agent does not wait for this look at what was there before. The recording does.
        while not any(isinstance(event.body, EffectsBefore) for event in events.events):
            time.sleep(0.01)
        try:
            refund(**fields)
        except ToolTimeout:
            refund(**fields)
        run.final("I refunded 50 for order-1.")
        run.read_effects()
    if store is not None:
        store.close()
    # An hour ago, so that the runs count as over at once.
    return [replace(event, at_ms=event.at_ms - 3_600_000) for event in events.events]


def main() -> None:
    FOLDER.mkdir(exist_ok=True)
    for name, mode in CASES.items():
        with tempfile.TemporaryDirectory() as folder:
            events = record(mode, Path(folder, "claims.db"))
        lines = ",\n".join(json.dumps(event.to_dict(), ensure_ascii=False) for event in events)
        (FOLDER / f"{name}.json").write_text(f"[\n{lines}\n]\n", encoding="utf-8")


if __name__ == "__main__":
    main()
