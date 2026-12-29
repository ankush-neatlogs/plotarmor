from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from plotarmor.interfaces import ToolTimeout, WriteRefused
from plotarmor.passport import action_receipts
from plotarmor.runtime import Armor
from plotarmor.schema import Batch

_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"customer_id": {"type": "string"}, "title": {"type": "string"}},
            },
        }
    },
    "required": ["items"],
}
_BATCH = Batch(
    "items", ("customer_id",), ("title",), "results", "identity", "status", ("done",), ("failed", "rejected")
)


class BatchShieldTest(unittest.TestCase):
    def make_tool(self) -> tuple[Armor, list[dict[str, Any]], list[list[dict[str, Any]]], dict[str, bool]]:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        ledger: list[dict[str, Any]] = []
        calls: list[list[dict[str, Any]]] = []
        faults = {"raise": False, "write_first": True}

        def read_back(identity: dict[str, Any]) -> list[dict[str, Any]]:
            return [record for record in ledger if record["customer_id"] == identity["customer_id"]]

        armor = Armor(
            "batch-agent",
            "1",
            events=Path(folder.name, "events.db"),
            actions=Path(folder.name, "actions.db"),
            mode="guard",
        )

        @armor.tool(
            side_effect="irreversible",
            timeout_ms=1,
            batch=_BATCH,
            effect_id_field="task_id",
            read_back=read_back,
            settle_ms=0,
            input_schema=_SCHEMA,
        )
        def create_tasks_batch(items: list[dict[str, Any]]) -> dict[str, Any]:
            calls.append(items)
            result = []
            for item in items:
                if faults["raise"] and not ledger and not faults["write_first"]:
                    raise ToolTimeout("lost before the first item")
                record = {"task_id": f"task-{len(ledger) + 1}", **item, "status": "done"}
                ledger.append(record)
                result.append(record)
                if faults["raise"] and result:
                    raise ToolTimeout("lost after the first item")
            return {"results": result}

        self.tool = create_tasks_batch
        return armor, ledger, calls, faults

    def run_batch(self, armor: Armor, items: list[dict[str, Any]]) -> Any:
        request = {"tool": "create_tasks_batch", "fields": {"items": items}}
        with armor.run(task_id="ticket-1", requests=[request]):
            return self.tool(items)

    def test_only_the_late_item_runs_again(self) -> None:
        armor, ledger, calls, faults = self.make_tool()
        faults.update({"raise": True, "write_first": True})
        with self.assertRaises(ToolTimeout):
            self.run_batch(armor, [{"customer_id": "A", "title": "a"}, {"customer_id": "B", "title": "b"}])
        time.sleep(0.01)
        faults["raise"] = False
        answer = self.run_batch(armor, [{"customer_id": "A", "title": "a"}, {"customer_id": "B", "title": "b"}])
        self.assertEqual(calls[1], [{"customer_id": "B", "title": "b"}])
        self.assertEqual([record["customer_id"] for record in ledger], ["A", "B"])
        self.assertEqual([record["customer_id"] for record in answer["results"]], ["A", "B"])

    def test_when_no_item_arrives_the_second_batch_runs_all_items(self) -> None:
        armor, ledger, calls, faults = self.make_tool()
        faults.update({"raise": True, "write_first": False})
        with self.assertRaises(ToolTimeout):
            self.run_batch(armor, [{"customer_id": "A", "title": "a"}, {"customer_id": "B", "title": "b"}])
        time.sleep(0.01)
        faults["raise"] = False
        answer = self.run_batch(armor, [{"customer_id": "A", "title": "a"}, {"customer_id": "B", "title": "b"}])
        self.assertEqual(calls[1], [{"customer_id": "A", "title": "a"}, {"customer_id": "B", "title": "b"}])
        self.assertEqual(len(ledger), 2)
        self.assertEqual(len(answer["results"]), 2)

    def test_same_item_twice_uses_two_slots(self) -> None:
        armor, ledger, calls, _ = self.make_tool()
        items = [{"customer_id": "A", "title": "a"}, {"customer_id": "A", "title": "a"}]
        first = self.run_batch(armor, items)
        second = self.run_batch(armor, items)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(ledger), 2)
        self.assertEqual([item["customer_id"] for item in first["results"]], ["A", "A"])
        self.assertEqual([item["customer_id"] for item in second["results"]], ["A", "A"])

    def test_results_follow_the_new_item_order(self) -> None:
        armor, ledger, calls, _ = self.make_tool()
        self.run_batch(armor, [{"customer_id": "A", "title": "a"}, {"customer_id": "B", "title": "b"}])
        answer = self.run_batch(armor, [{"customer_id": "B", "title": "b"}, {"customer_id": "A", "title": "a"}])
        self.assertEqual(len(calls), 1)
        self.assertEqual([item["customer_id"] for item in answer["results"]], ["B", "A"])
        self.assertEqual(len(ledger), 2)

    def test_old_and_new_items_share_one_answer(self) -> None:
        armor, ledger, calls, _ = self.make_tool()
        self.run_batch(armor, [{"customer_id": "A", "title": "a"}])
        answer = self.run_batch(armor, [{"customer_id": "A", "title": "a"}, {"customer_id": "C", "title": "c"}])
        self.assertEqual(calls[1], [{"customer_id": "C", "title": "c"}])
        self.assertEqual([item["customer_id"] for item in answer["results"]], ["A", "C"])
        self.assertEqual([item["customer_id"] for item in ledger], ["A", "C"])

    def test_raw_writes_each_batch_twice_but_guard_writes_items_once(self) -> None:
        armor, ledger, _, _ = self.make_tool()
        items = [{"customer_id": "A", "title": "a"}, {"customer_id": "B", "title": "b"}]
        raw = armor.tools["create_tasks_batch"].function
        raw(items)
        raw(items)
        self.assertEqual(len(ledger), 4)
        ledger.clear()
        self.run_batch(armor, items)
        self.run_batch(armor, items)
        self.assertEqual(len(ledger), 2)

    def test_passport_has_one_receipt_per_item(self) -> None:
        armor, _, _, _ = self.make_tool()
        items = [{"customer_id": "A", "title": "a"}, {"customer_id": "B", "title": "b"}]
        request = {"tool": "create_tasks_batch", "fields": {"items": items}}
        with armor.run(task_id="ticket-1", requests=[request]) as run:
            self.tool(items)
        receipts = action_receipts(armor.read(run.id))
        self.assertEqual(len(receipts), 2)
        self.assertEqual({receipt.action.identity["customer_id"] for receipt in receipts}, {"A", "B"})

    def test_changed_content_refuses_the_item(self) -> None:
        armor, ledger, calls, _ = self.make_tool()
        self.run_batch(armor, [{"customer_id": "A", "title": "a"}])
        with self.assertRaises(WriteRefused) as caught:
            self.run_batch(armor, [{"customer_id": "A", "title": "changed"}])
        self.assertEqual(caught.exception.code, "refuse_conflict")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(ledger), 1)


if __name__ == "__main__":
    unittest.main()
