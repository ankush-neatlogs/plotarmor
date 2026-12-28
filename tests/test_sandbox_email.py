"""Behavior checks for the fake email tool pack."""

from __future__ import annotations

import unittest

from plotarmor.interfaces import FoundEffect, ToolError
from plotarmor.sandbox.email import EmailPack


class EmailPackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pack = EmailPack()

    def test_send_and_list(self) -> None:
        result = self.pack.send_email(["a@example.test", "b@example.test"], "Hi", "Body")
        self.assertEqual(result["message_id"], "msg-1")
        self.assertEqual(result["delivered_to"], ["a@example.test", "b@example.test"])
        listed = self.pack.list_sent()
        self.assertEqual(listed, {"messages": [result]})
        self.assertEqual(len(self.pack.ledger), 1)
        self.assertEqual(self.pack.ledger[0]["order"], 1)
        self.assertEqual(self.pack.ledger[0]["tool"], "send_email")
        self.assertEqual(
            self.pack.ledger[0]["fields"],
            {"to": ["a@example.test", "b@example.test"], "subject": "Hi", "body": "Body"},
        )

    def test_duplicate_send_is_two_messages(self) -> None:
        first = self.pack.send_email(["a@example.test"], "Hi", "Body")
        second = self.pack.send_email(["a@example.test"], "Hi", "Body")
        self.assertNotEqual(first["message_id"], second["message_id"])
        self.assertEqual(len(self.pack.list_sent()["messages"]), 2)
        self.assertEqual(len(self.pack.ledger), 2)

    def test_invalid_recipient_has_no_effect(self) -> None:
        for recipients in ([], ["  "], "a@example.test"):
            with self.subTest(recipients=recipients):
                with self.assertRaises(ToolError) as caught:
                    self.pack.send_email(recipients, "Hi", "Body")  # type: ignore[arg-type]
                self.assertEqual(caught.exception.code, "invalid_recipient")
        self.assertEqual(self.pack.list_sent(), {"messages": []})
        self.assertEqual(self.pack.ledger, [])

    def test_partial_send_hook_shows_partial_delivery(self) -> None:
        result = self.pack.partial_send_email(
            ["a@example.test", "b@example.test", "c@example.test"],
            "Hi",
            "Body",
            ["a@example.test"],
        )
        self.assertEqual(result["to"], ["a@example.test", "b@example.test", "c@example.test"])
        self.assertEqual(result["delivered_to"], ["a@example.test"])
        self.assertEqual(self.pack.ledger[0]["result"], result)
        self.assertEqual(self.pack.list_sent()["messages"][0]["delivered_to"], ["a@example.test"])

    def test_read_back_and_slow_visibility(self) -> None:
        pack = EmailPack(visibility_delay_ms=20)
        result = pack.send_email(["a@example.test"], "Hi", "Body")
        tool = pack.tools()["send_email"]
        assert tool.read_back is not None
        self.assertEqual(tool.read_back({"to": ["a@example.test"]}), ())
        pack.advance(20)
        self.assertEqual(
            tool.read_back({"to": ["a@example.test"]}),
            (
                FoundEffect(
                    "msg-1",
                    {"to": ["a@example.test"], "subject": "Hi", "body": "Body"},
                    result,
                ),
            ),
        )
        self.assertEqual(tool.read_back({"to": ["other@example.test"]}), ())

    def test_instances_and_snapshot(self) -> None:
        first = EmailPack()
        second = EmailPack()
        self.assertEqual(first.snapshot(), second.snapshot())
        first.send_email(["a@example.test"], "Hi", "Body")
        self.assertEqual(second.list_sent(), {"messages": []})
        self.assertNotEqual(first.snapshot(), second.snapshot())
        self.assertEqual(first.snapshot(), first.snapshot())

    def test_sending_never_touches_the_network(self) -> None:
        from unittest import mock

        with mock.patch("socket.socket", side_effect=AssertionError("network used")):
            result = self.pack.send_email(["a@example.test"], "Hi", "Body")
        self.assertEqual(result["delivered_to"], ["a@example.test"])


if __name__ == "__main__":
    unittest.main()
