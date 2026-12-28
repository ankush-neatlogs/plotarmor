"""Behavior checks for the fake database tool pack."""

from __future__ import annotations

import unittest

from plotarmor.interfaces import ToolError
from plotarmor.sandbox.database import DatabasePack


def state() -> dict:
    return {
        "tables": {
            "users": [
                {"id": "u-1", "name": "Ada", "status": "active"},
                {"id": "u-2", "name": "Sam", "status": "active"},
                {"id": "u-3", "name": "Kim", "status": "paused"},
            ]
        }
    }


class DatabasePackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pack = DatabasePack(state())

    def test_query_insert_update_delete(self) -> None:
        self.assertEqual(len(self.pack.query("users")["rows"]), 3)
        self.assertEqual(len(self.pack.query("users", {"status": "active"})["rows"]), 2)
        inserted = self.pack.insert_row("users", "u-4", {"name": "Lee", "status": "active"})
        self.assertEqual(inserted, {"id": "u-4", "name": "Lee", "status": "active"})
        updated = self.pack.update_row("users", {"status": "active"}, {"status": "paused"})
        self.assertEqual(updated["updated_ids"], ["u-1", "u-2", "u-4"])
        deleted = self.pack.delete_row("users", {"status": "paused"})
        self.assertEqual(deleted["deleted_ids"], ["u-1", "u-2", "u-3", "u-4"])
        self.assertEqual(self.pack.query("users")["rows"], [])
        self.assertEqual(len(self.pack.ledger), 3)
        self.assertEqual([entry["order"] for entry in self.pack.ledger], [1, 2, 3])

    def test_errors_have_no_effect(self) -> None:
        cases = [
            (lambda: self.pack.query("missing"), "table_not_found"),
            (lambda: self.pack.insert_row("missing", "x", {"name": "X"}), "table_not_found"),
            (lambda: self.pack.insert_row("users", "u-1", {"name": "X"}), "duplicate_row"),
            (lambda: self.pack.insert_row("users", "", {"name": "X"}), "invalid_row"),
            (lambda: self.pack.insert_row("users", "u-5", {"id": "u-5"}), "invalid_row"),
            (lambda: self.pack.update_row("missing", {}, {"status": "x"}), "table_not_found"),
            (lambda: self.pack.update_row("users", {}, {}), "invalid_update"),
            (lambda: self.pack.update_row("users", [], {"status": "x"}), "invalid_query"),
            (lambda: self.pack.delete_row("missing", {}), "table_not_found"),
            (lambda: self.pack.delete_row("users", []), "invalid_query"),
        ]
        for call, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.pack.ledger, [])
        self.assertEqual(len(self.pack.query("users")["rows"]), 3)

    def test_effect_fields_hold_only_written_arguments(self) -> None:
        self.pack.update_row("users", {"status": "active"}, {"status": "paused"})
        update = self.pack.tools()["update_row"]
        assert update.read_back is not None
        effects = update.read_back({"table": "users", "where": {"status": "active"}})
        self.assertEqual(
            effects[0].fields,
            {"table": "users", "where": {"status": "active"}, "values": {"status": "paused"}},
        )
        self.pack.delete_row("users", {"id": "u-1"})
        delete = self.pack.tools()["delete_row"]
        assert delete.read_back is not None
        deleted = delete.read_back({"table": "users", "where": {"id": "u-1"}})
        self.assertEqual(deleted[0].fields, {"table": "users", "where": {"id": "u-1"}})

    def test_partial_update_hook_leaves_detectable_state(self) -> None:
        result = self.pack.partial_update_row(
            "users", {"status": "active"}, {"status": "paused"}, ["u-1"]
        )
        self.assertEqual(result["updated_ids"], ["u-1"])
        rows = {row["id"]: row for row in self.pack.query("users")["rows"]}
        self.assertEqual(rows["u-1"]["status"], "paused")
        self.assertEqual(rows["u-2"]["status"], "active")
        self.assertEqual(result["updated_ids"], ["u-1"])
        self.assertEqual(
            self.pack.ledger[0]["fields"],
            {
                "table": "users",
                "where": {"status": "active"},
                "values": {"status": "paused"},
            },
        )
        self.assertEqual(self.pack.ledger[0]["tool"], "update_row")

    def test_repeated_natural_updates_and_deletes_have_no_second_effect(self) -> None:
        first = self.pack.update_row("users", {"id": "u-1"}, {"status": "paused"})
        second = self.pack.update_row("users", {"id": "u-1"}, {"status": "paused"})
        self.assertEqual(first["updated_ids"], ["u-1"])
        self.assertEqual(second["updated_ids"], [])
        self.assertEqual(len(self.pack.ledger), 1)
        self.pack.delete_row("users", {"id": "u-1"})
        self.pack.delete_row("users", {"id": "u-1"})
        self.assertEqual(len(self.pack.ledger), 2)

    def test_read_back_matches_ledger_after_visibility(self) -> None:
        pack = DatabasePack(state(), visibility_delay_ms=30)
        inserted = pack.insert_row("users", "u-4", {"name": "Lee", "status": "active"})
        updated = pack.update_row("users", {"status": "active"}, {"status": "paused"})
        tools = pack.tools()
        assert tools["insert_row"].read_back is not None
        assert tools["update_row"].read_back is not None
        self.assertEqual(
            tools["insert_row"].read_back({"table": "users", "row_id": "u-4"}), ()
        )
        pack.advance(30)
        insert_effects = tools["insert_row"].read_back({"table": "users", "row_id": "u-4"})
        self.assertEqual(len(insert_effects), 1)
        self.assertEqual(insert_effects[0].result, inserted)
        self.assertEqual(insert_effects[0].effect_id, "u-4")
        update_effects = tools["update_row"].read_back(
            {"table": "users", "where": {"status": "active"}}
        )
        self.assertEqual(len(update_effects), 1)
        self.assertEqual(update_effects[0].result, updated)

    def test_instances_and_snapshot(self) -> None:
        first = DatabasePack(state())
        second = DatabasePack(state())
        self.assertEqual(first.snapshot(), second.snapshot())
        first.delete_row("users", {"id": "u-1"})
        self.assertEqual(len(second.query("users")["rows"]), 3)
        self.assertNotEqual(first.snapshot(), second.snapshot())
        self.assertEqual(first.snapshot(), first.snapshot())


if __name__ == "__main__":
    unittest.main()
