"""Behavior checks for the fake database tool pack."""

from __future__ import annotations

import random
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


def invoice_state(**settings: object) -> dict:
    rows = [
        {"id": f"INV-30-{number}", "status": "open"}
        for number in range(1, 6)
    ]
    return {"tables": {"invoices": rows}, **settings}


UPDATE_OPEN_INVOICES = {
    "table": "invoices",
    "where": {"status": "open"},
    "values": {"status": "paid"},
}


def partially_paid_pack() -> DatabasePack:
    pack = DatabasePack(invoice_state(partial_write_rows=3), visibility_delay_ms=5)
    write_part = pack.tools()["update_row"].write_part
    assert write_part is not None
    try:
        write_part(UPDATE_OPEN_INVOICES, random.Random(130))
    except ToolError as error:
        if error.code != "partial_write":
            raise
    else:
        raise AssertionError("partial write did not raise")
    pack.advance(7)
    pack.query("invoices", {"status": "paid"})
    return pack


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

    def test_partial_write_setting_updates_three_of_five_rows_with_a_seed(self) -> None:
        first = DatabasePack(invoice_state(partial_write_rows=3))
        second = DatabasePack(invoice_state(partial_write_rows=3))
        for pack in (first, second):
            tool = pack.tools()["update_row"]
            assert tool.write_part is not None
            with self.assertRaises(ToolError) as caught:
                tool.write_part(UPDATE_OPEN_INVOICES, random.Random(130))
            self.assertEqual(caught.exception.code, "partial_write")
        self.assertEqual(first.state(), second.state())
        paid_ids = [row["id"] for row in first.query("invoices", {"status": "paid"})["rows"]]
        open_ids = [row["id"] for row in first.query("invoices", {"status": "open"})["rows"]]
        self.assertEqual(len(paid_ids), 3)
        self.assertEqual(len(open_ids), 2)
        self.assertEqual(first.ledger[0]["fields"], UPDATE_OPEN_INVOICES)
        self.assertEqual(first.ledger[0]["result"]["updated_ids"], paid_ids)
        self.assertEqual(len(first.effects()), 1)

    def test_partial_write_setting_rejects_invalid_values(self) -> None:
        for bad in (0, -1, True, False, 1.5, "3"):
            with self.subTest(value=bad):
                with self.assertRaisesRegex(ValueError, "partial_write_rows"):
                    DatabasePack(invoice_state(partial_write_rows=bad))
                with self.assertRaisesRegex(ValueError, "partial_write_rows"):
                    DatabasePack(invoice_state(), partial_write_rows=bad)
        pack = DatabasePack(invoice_state(partial_write_rows=None))
        self.assertEqual(pack.state(), DatabasePack(invoice_state()).state())

    def test_partial_write_hook_negative_arguments_have_no_effect(self) -> None:
        pack = DatabasePack(invoice_state(partial_write_rows=3))
        tool = pack.tools()["update_row"]
        assert tool.write_part is not None
        cases = [
            ({**UPDATE_OPEN_INVOICES, "table": "missing"}, "table_not_found"),
            ({**UPDATE_OPEN_INVOICES, "where": []}, "invalid_query"),
            ({**UPDATE_OPEN_INVOICES, "values": {}}, "invalid_update"),
            ({**UPDATE_OPEN_INVOICES, "values": {"id": "x"}}, "invalid_update"),
        ]
        for arguments, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    tool.write_part(arguments, random.Random(130))
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(pack.ledger, [])
        self.assertEqual(len(pack.query("invoices")["rows"]), 5)

    def test_partial_write_default_preserves_two_of_five_and_snapshot(self) -> None:
        pack = DatabasePack(invoice_state())
        snapshot = pack.snapshot()
        self.assertNotIn("partial_write_rows", snapshot)
        tool = pack.tools()["update_row"]
        assert tool.write_part is not None
        with self.assertRaises(ToolError) as caught:
            tool.write_part(UPDATE_OPEN_INVOICES, random.Random(130))
        self.assertEqual(caught.exception.code, "partial_write")
        paid = pack.query("invoices", {"status": "paid"})["rows"]
        self.assertEqual(len(paid), 2)
        restored = DatabasePack(snapshot)
        self.assertEqual(restored.snapshot(), snapshot)

    def test_partial_write_setting_survives_snapshot_and_replays_the_same_rows(self) -> None:
        original = DatabasePack(invoice_state(partial_write_rows=3))
        snapshot = original.snapshot()
        self.assertEqual(snapshot["partial_write_rows"], 3)
        restored = DatabasePack(snapshot)
        reset = DatabasePack(invoice_state())
        reset.reset(snapshot)
        for pack in (original, restored, reset):
            tool = pack.tools()["update_row"]
            assert tool.write_part is not None
            with self.assertRaises(ToolError) as caught:
                tool.write_part(UPDATE_OPEN_INVOICES, random.Random(130))
            self.assertEqual(caught.exception.code, "partial_write")
        self.assertEqual(original.state(), restored.state())
        self.assertEqual(original.state(), reset.state())
        self.assertEqual(original.snapshot(), restored.snapshot())
        self.assertEqual(original.snapshot(), reset.snapshot())

    def test_legacy_snapshot_restore_overrides_existing_partial_write_settings(self) -> None:
        legacy = DatabasePack(invoice_state()).snapshot()
        self.assertNotIn("partial_write_rows", legacy)
        reset_pack = DatabasePack(invoice_state(partial_write_rows=3))
        reset_pack.reset(legacy)
        restored = DatabasePack(legacy, partial_write_rows=3)
        for pack in (reset_pack, restored):
            with self.subTest(pack=pack):
                self.assertEqual(pack.snapshot(), legacy)
                tool = pack.tools()["update_row"]
                assert tool.write_part is not None
                with self.assertRaises(ToolError) as caught:
                    tool.write_part(UPDATE_OPEN_INVOICES, random.Random(130))
                self.assertEqual(caught.exception.code, "partial_write")
                paid = pack.query("invoices", {"status": "paid"})["rows"]
                self.assertEqual(len(paid), 2)

    def test_constructor_partial_write_setting_and_changed_snapshots(self) -> None:
        configured = DatabasePack(invoice_state(), partial_write_rows=3)
        self.assertEqual(configured.snapshot()["partial_write_rows"], 3)
        tool = configured.tools()["update_row"]
        assert tool.write_part is not None
        with self.assertRaises(ToolError) as caught:
            tool.write_part(UPDATE_OPEN_INVOICES, random.Random(130))
        self.assertEqual(caught.exception.code, "partial_write")
        self.assertEqual(len(configured.query("invoices", {"status": "paid"})["rows"]), 3)
        one = DatabasePack(invoice_state(partial_write_rows=1)).snapshot()
        changed = DatabasePack(one, partial_write_rows=3)
        configured.reset(one)
        for pack in (configured, changed):
            with self.subTest(pack=pack):
                self.assertEqual(pack.snapshot(), one)
                tool = pack.tools()["update_row"]
                assert tool.write_part is not None
                with self.assertRaises(ToolError) as caught:
                    tool.write_part(UPDATE_OPEN_INVOICES, random.Random(130))
                self.assertEqual(caught.exception.code, "partial_write")
                paid = pack.query("invoices", {"status": "paid"})["rows"]
                self.assertEqual(len(paid), 1)

    def test_retry_after_partial_write_updates_only_the_remaining_rows(self) -> None:
        pack = DatabasePack(invoice_state(partial_write_rows=3))
        tool = pack.tools()["update_row"]
        assert tool.write_part is not None
        with self.assertRaises(ToolError) as caught:
            tool.write_part(UPDATE_OPEN_INVOICES, random.Random(130))
        self.assertEqual(caught.exception.code, "partial_write")
        partial_ids = [row["id"] for row in pack.query("invoices", {"status": "paid"})["rows"]]
        remaining_ids = [row["id"] for row in pack.query("invoices", {"status": "open"})["rows"]]
        self.assertEqual(len(partial_ids), 3)
        self.assertEqual(len(remaining_ids), 2)
        restored = DatabasePack(pack.snapshot())
        result = pack.update_row("invoices", {"status": "open"}, {"status": "paid"})
        restored_result = restored.update_row("invoices", {"status": "open"}, {"status": "paid"})
        self.assertEqual(result, restored_result)
        self.assertEqual(result["updated_ids"], remaining_ids)
        self.assertTrue(set(partial_ids).isdisjoint(result["updated_ids"]))
        self.assertEqual(len(pack.ledger), 2)
        self.assertEqual(pack.ledger[0]["result"]["updated_ids"], partial_ids)
        self.assertEqual(pack.snapshot(), restored.snapshot())
        paid_ids = {row["id"] for row in pack.query("invoices", {"status": "paid"})["rows"]}
        self.assertEqual(len(paid_ids), 5)

    def test_rejected_snapshot_reset_changes_no_ledger_or_setting(self) -> None:
        populated = DatabasePack(invoice_state(partial_write_rows=3))
        tool = populated.tools()["update_row"]
        assert tool.write_part is not None
        with self.assertRaises(ToolError) as caught:
            tool.write_part(UPDATE_OPEN_INVOICES, random.Random(130))
        self.assertEqual(caught.exception.code, "partial_write")
        populated_snapshot = populated.snapshot()
        self.assertEqual(len(populated.ledger), 1)

        empty = DatabasePack(invoice_state())
        empty_snapshot = empty.snapshot()
        empty_state = empty.state()
        bad_snapshot = {**populated_snapshot, "partial_write_rows": -1}
        with self.assertRaisesRegex(ValueError, "partial_write_rows"):
            empty.reset(bad_snapshot)
        self.assertEqual(empty.snapshot(), empty_snapshot)
        self.assertEqual(empty.state(), empty_state)
        self.assertEqual(empty.ledger, [])
        self.assertEqual(populated.snapshot(), populated_snapshot)
        self.assertEqual(len(populated.ledger), 1)

    def test_rejected_raw_reset_preserves_the_existing_ledger_and_setting(self) -> None:
        populated = DatabasePack(invoice_state(partial_write_rows=3))
        tool = populated.tools()["update_row"]
        assert tool.write_part is not None
        with self.assertRaises(ToolError) as caught:
            tool.write_part(UPDATE_OPEN_INVOICES, random.Random(130))
        self.assertEqual(caught.exception.code, "partial_write")
        before_snapshot = populated.snapshot()
        before_state = populated.state()
        self.assertEqual(len(populated.ledger), 1)

        with self.assertRaisesRegex(ValueError, "partial_write_rows"):
            populated.reset(invoice_state(partial_write_rows=-1))
        self.assertEqual(populated.snapshot(), before_snapshot)
        self.assertEqual(populated.state(), before_state)
        self.assertEqual(len(populated.ledger), 1)
        self.assertEqual(populated.snapshot()["partial_write_rows"], 3)

    def test_raw_table_named_partial_write_rows_resets_as_data(self) -> None:
        raw = {"partial_write_rows": [{"id": "x"}]}
        pack = DatabasePack(raw)
        self.assertEqual(pack.query("partial_write_rows", {"id": "x"})["rows"], [{"id": "x"}])
        pack.reset(raw)
        self.assertEqual(pack.state(), raw)
        self.assertNotIn("partial_write_rows", pack.snapshot())

        configured = DatabasePack(invoice_state(partial_write_rows=3))
        configured.reset(raw)
        self.assertEqual(configured.state(), raw)
        self.assertEqual(configured.snapshot()["partial_write_rows"], 3)

    def _assert_rejected_reset_keeps_pack(
        self, pack: DatabasePack, bad: object, message: str | None = None
    ) -> None:
        before_snapshot = pack.snapshot()
        before_state = pack.state()
        before_ledger = pack.ledger
        before_calls = pack.calls()
        before_now = pack.now_ms
        if message is None:
            with self.assertRaises(ValueError):
                pack.reset(bad)
        else:
            with self.assertRaisesRegex(ValueError, message):
                pack.reset(bad)
        self.assertEqual(pack.snapshot(), before_snapshot)
        self.assertEqual(pack.state(), before_state)
        self.assertEqual(pack.ledger, before_ledger)
        self.assertEqual(pack.calls(), before_calls)
        self.assertEqual(pack.now_ms, before_now)

    def test_rejected_malformed_tables_preserve_existing_state(self) -> None:
        cases = [
            {"tables": {"invoices": None}},
            {"tables": {"invoices": {"id": "INV-30-1"}}},
            {"invoices": "not-a-list"},
            {"tables": "not-a-mapping"},
            [("invoices", "not-a-list")],
        ]
        for bad in cases:
            with self.subTest(bad=bad):
                self._assert_rejected_reset_keeps_pack(partially_paid_pack(), bad)

    def test_rejected_malformed_rows_preserve_existing_state(self) -> None:
        cases = [
            {"tables": {"invoices": ["not-an-object"]}},
            {"tables": {"invoices": [{"status": "open"}]}},
            {"invoices": ["not-an-object"]},
            {"invoices": [{"status": "open"}]},
        ]
        for bad in cases:
            with self.subTest(bad=bad):
                self._assert_rejected_reset_keeps_pack(partially_paid_pack(), bad)

    def test_list_items_reset_with_invalid_partial_write_rows_preserves_evidence(self) -> None:
        pack = partially_paid_pack()
        self._assert_rejected_reset_keeps_pack(
            pack,
            list(invoice_state(partial_write_rows=-1).items()),
            "partial_write_rows",
        )

    def test_malformed_table_and_partial_write_rows_reset_preserves_evidence(self) -> None:
        pack = partially_paid_pack()
        self._assert_rejected_reset_keeps_pack(
            pack,
            {"tables": {"invoices": None}, "partial_write_rows": -1},
        )

    def test_rejected_malformed_snapshots_preserve_existing_state(self) -> None:
        snapshot = partially_paid_pack().snapshot()
        cases = [
            {**snapshot, "tables": {"invoices": None}},
            {**snapshot, "tables": {"invoices": ["not-an-object"]}},
            {**snapshot, "tables": {"invoices": [{"status": "open"}]}},
        ]
        for bad in cases:
            with self.subTest(bad=bad):
                self._assert_rejected_reset_keeps_pack(partially_paid_pack(), bad)

    def test_valid_resets_restore_state_and_keep_copies_isolated(self) -> None:
        source = partially_paid_pack()
        snapshot = source.snapshot()
        restored = DatabasePack(invoice_state(), visibility_delay_ms=30)
        restored.reset(snapshot)
        self.assertEqual(restored.snapshot(), snapshot)
        self.assertEqual(len(restored.ledger), 1)
        self.assertEqual(len(restored.calls()), 2)
        self.assertEqual(restored.now_ms, 7)
        self.assertEqual(restored.visibility_delay_ms, 5)
        snapshot["tables"]["invoices"][0]["status"] = "changed"
        self.assertEqual(restored.snapshot()["tables"], source.snapshot()["tables"])

        reset_pack = DatabasePack(invoice_state(partial_write_rows=3), visibility_delay_ms=30)
        updated = reset_pack.update_row("invoices", {"id": "INV-30-1"}, {"status": "paid"})
        self.assertEqual(updated["updated_ids"], ["INV-30-1"])
        reset_pack.advance(4)
        replacement = invoice_state(partial_write_rows=1)
        reset_pack.reset(list(replacement.items()))
        self.assertEqual(reset_pack.state(), replacement["tables"])
        self.assertEqual(reset_pack.snapshot()["partial_write_rows"], 1)
        self.assertEqual(reset_pack.ledger, [])
        self.assertEqual(reset_pack.calls(), ())
        self.assertEqual(reset_pack.now_ms, 0)
        self.assertEqual(reset_pack.visibility_delay_ms, 30)
        replacement["tables"]["invoices"][0]["status"] = "changed"
        self.assertEqual(
            reset_pack.query("invoices", {"id": "INV-30-1"})["rows"][0]["status"],
            "open",
        )

        reset_pack.reset(invoice_state())
        self.assertEqual(reset_pack.snapshot()["partial_write_rows"], 1)
        self.assertEqual(reset_pack.state(), invoice_state()["tables"])

        raw = {"invoices": [{"id": "INV-30-9", "status": "open"}]}
        reset_pack.reset(raw)
        self.assertEqual(reset_pack.state(), raw)
        self.assertEqual(reset_pack.snapshot()["partial_write_rows"], 1)
        self.assertEqual(reset_pack.visibility_delay_ms, 30)


if __name__ == "__main__":
    unittest.main()
