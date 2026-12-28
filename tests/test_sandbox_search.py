"""Behavior checks for the fake search tool pack."""

from __future__ import annotations

import unittest

from plotarmor.interfaces import ToolError
from plotarmor.sandbox.search import SearchPack


def state() -> dict:
    return {
        "corpus": [
            {"id": "doc-1", "title": "Refund policy", "text": "How refunds work."},
            {"id": "doc-2", "title": "Refund limits", "text": "Refund caps."},
            {"id": "doc-3", "title": "Refund timing", "text": "Refund days."},
            {"id": "doc-4", "title": "Refund help", "text": "Refund support."},
            {"id": "doc-5", "title": "Refund teams", "text": "Refund contacts."},
            {"id": "doc-6", "title": "Billing", "text": "Invoices."},
        ]
    }


class SearchPackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pack = SearchPack(state())

    def test_paged_search_returns_every_match_once(self) -> None:
        seen = []
        cursor = None
        pages = []
        while True:
            page = self.pack.search("refund", cursor, limit=2)
            pages.append(page)
            seen.extend(item["id"] for item in page["items"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(seen, ["doc-1", "doc-2", "doc-3", "doc-4", "doc-5"])
        self.assertEqual([len(page["items"]) for page in pages], [2, 2, 1])
        self.assertIsNone(pages[-1]["next_cursor"])

    def test_errors(self) -> None:
        cases = [
            (lambda: self.pack.search(""), "invalid_query"),
            (lambda: self.pack.search("refund", limit=0), "invalid_limit"),
            (lambda: self.pack.search("refund", cursor="bad"), "invalid_cursor"),
            (lambda: self.pack.search("refund", cursor="cursor-x"), "invalid_cursor"),
        ]
        for call, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.pack.ledger, [])

    def test_stale_and_missing_results_can_be_scheduled_from_starting_state(self) -> None:
        state_data = state()
        state_data["stale"] = [
            {"query": "refund", "item_id": "doc-1", "replacement": {"title": "Stale title"}}
        ]
        state_data["missing"] = [{"query": "refund", "item_id": "doc-2"}]
        pack = SearchPack(state_data)
        page = pack.search("refund", limit=10)
        self.assertEqual([item["id"] for item in page["items"]], ["doc-1", "doc-3", "doc-4", "doc-5"])
        self.assertEqual(page["items"][0]["title"], "Stale title")
        self.assertEqual(pack.snapshot()["stale"], state_data["stale"])
        self.assertEqual(pack.snapshot()["missing"], state_data["missing"])

    def test_stale_and_missing_results_can_be_scheduled(self) -> None:
        self.pack.schedule_stale("refund", "doc-1", {"title": "Old refund policy"})
        self.pack.schedule_missing("refund", "doc-2")
        page = self.pack.search("refund", limit=10)
        self.assertEqual([item["id"] for item in page["items"]], ["doc-1", "doc-3", "doc-4", "doc-5"])
        self.assertEqual(page["items"][0]["title"], "Old refund policy")
        snapshot = self.pack.snapshot()
        self.assertEqual(snapshot["stale"][0]["item_id"], "doc-1")
        self.assertEqual(snapshot["missing"][0]["item_id"], "doc-2")

    def test_pagination_tool_definition_and_visibility_delay_is_inert(self) -> None:
        tool = self.pack.tools()["search"]
        self.assertIsNotNone(tool.definition.pagination)
        assert tool.definition.pagination is not None
        self.assertEqual(tool.definition.pagination.cursor_argument, "cursor")
        pack = SearchPack(state(), visibility_delay_ms=50)
        self.assertEqual(pack.search("billing")["items"][0]["id"], "doc-6")
        self.assertEqual(pack.ledger, [])

    def test_stale_replacement_must_match_output_schema_at_creation(self) -> None:
        for replacement in ({"title": 7}, {"text": None}, {"title": "ok", "extra": True}):
            with self.subTest(replacement=replacement):
                state_data = state()
                state_data["stale"] = [
                    {"query": "refund", "item_id": "doc-1", "replacement": replacement}
                ]
                with self.assertRaises(ValueError):
                    SearchPack(state_data)
        with self.assertRaises(ValueError):
            self.pack.schedule_stale("refund", "doc-1", {"title": 7})

    def test_cursor_is_bound_to_its_query(self) -> None:
        first = self.pack.search("refund", limit=2)
        cursor = first["next_cursor"]
        self.assertIsNotNone(cursor)
        assert cursor is not None
        with self.assertRaises(ToolError) as caught:
            self.pack.search("billing", cursor=cursor)
        self.assertEqual(caught.exception.code, "invalid_cursor")
        second = self.pack.search("refund", cursor=cursor, limit=2)
        self.assertEqual([item["id"] for item in second["items"]], ["doc-3", "doc-4"])

    def test_instances_and_snapshot(self) -> None:
        first = SearchPack(state())
        second = SearchPack(state())
        self.assertEqual(first.snapshot(), second.snapshot())
        first.schedule_missing("refund", "doc-1")
        self.assertEqual(len(second.search("refund", limit=10)["items"]), 5)
        self.assertNotEqual(first.snapshot(), second.snapshot())
        self.assertEqual(first.snapshot(), first.snapshot())


if __name__ == "__main__":
    unittest.main()
