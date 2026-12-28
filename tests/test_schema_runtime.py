"""The contracts of the runtime lanes: strict reading, tool rules, action identity, payloads."""

from __future__ import annotations

import unittest
from dataclasses import replace
from typing import Any

from plotarmor import schema as s
from plotarmor.schema.jsonschema import mismatches, unsupported
from tests.test_chain import REFUND, context


def action(arguments: dict[str, Any], **changes: Any) -> s.ExternalAction:
    return s.ExternalAction.of(replace(context(), **changes), REFUND, arguments)


class RecordTest(unittest.TestCase):
    def event(self) -> s.Event:
        body = s.RunStarted(context(), (REFUND,))
        return s.Event("org-demo", "project-demo", "run-1", 1, 0, body)

    def test_round_trip(self) -> None:
        event = self.event()
        self.assertEqual(s.Event.from_dict(event.to_dict()), event)

    def test_refuses_bad_data_and_says_where(self) -> None:
        cases = [
            (lambda d: d.update(extra=1), "Event: unknown key 'extra'"),
            (lambda d: d.pop("seq"), "Event: missing key 'seq'"),
            (lambda d: d.update(seq=True), "Event.seq: must be a whole number"),
            (lambda d: d.update(seq=2), "Event.body: run_started is the first"),
            (lambda d: d.update(org_id=" "), "Event.org_id: must be a non-empty"),
            (lambda d: d.update(org_id="org-other"), "Event.body.context: must have the scope"),
            (lambda d: d.update(schema_version="plotarmor.event/v2"), "Event.schema_version: must be"),
            (lambda d: d["body"].update(kind="other"), "Event.body.kind: must be one of run_started"),
            (lambda d: d["body"]["context"].update(mode="on"), "Event.body.context.mode: must be"),
        ]
        for change, message in cases:
            with self.subTest(message):
                data = self.event().to_dict()
                change(data)
                with self.assertRaises(s.ContractError) as caught:
                    s.Event.from_dict(data)
                self.assertIn(message, str(caught.exception))

    def test_a_record_built_in_python_is_checked_too(self) -> None:
        with self.assertRaisesRegex(s.ContractError, "FaultSpec.on_call"):
            s.FaultSpec("fault-1", s.FaultKind.SLOW, "search", on_call=0)

    def test_a_record_keeps_its_own_copy(self) -> None:
        arguments = {"order_id": "order-1", "tags": ["a"]}
        payload = s.Payload.of(arguments)
        arguments["tags"].append("b")
        self.assertEqual(payload.value["tags"], ["a"])


class ToolDefTest(unittest.TestCase):
    def test_refuses_definitions_that_cannot_protect_a_write(self) -> None:
        cases: list[tuple[dict[str, Any], str]] = [
            ({"timeout_ms": None}, "timeout_ms"),
            ({"identity_fields": ("nothing",)}, "does not define 'nothing'"),
            ({"identity_fields": ("order_id", "amount_minor")}, "once in identity and content"),
            ({"side_effect": s.SideEffectKind.READ}, "a read has no action"),
            ({"key_argument": "order_id"}, "idempotency 'key'"),
            ({"key_argument": "order_id", "idempotency": s.Idempotency.KEY}, "the agent makes it up"),
            ({"not_applicable": {"idempotency": "no"}}, "always applies"),
        ]
        for changes, message in cases:
            with self.subTest(message), self.assertRaisesRegex(s.ContractError, message):
                replace(REFUND, **changes)

    def test_an_undeclared_side_effect_is_not_a_read(self) -> None:
        tool = s.ToolDef("anything", "1", {"type": "object"}, s.SideEffectKind.UNKNOWN)
        self.assertTrue(tool.writes)
        self.assertFalse(tool.protected)


class ActionTest(unittest.TestCase):
    def test_only_the_owners_identity_enters_the_key(self) -> None:
        first = action({"order_id": "order-1", "amount_minor": 5000, "note": "a", "key": "k1"})
        again = action({"order_id": " order-1", "amount_minor": 5000.0, "note": "b", "key": "k2"})
        self.assertEqual((first.key, first.content_sha256), (again.key, again.content_sha256))

    def test_another_amount_is_the_same_action_with_other_content(self) -> None:
        first = action({"order_id": "order-1", "amount_minor": 5000})
        other = action({"order_id": "order-1", "amount_minor": 6000})
        self.assertEqual(first.key, other.key)
        self.assertNotEqual(first.content_sha256, other.content_sha256)

    def test_other_work_or_tenant_is_another_action(self) -> None:
        arguments = {"order_id": "order-1", "amount_minor": 5000}
        keys = {
            action(arguments, **changes).key
            for changes in (
                {},
                {"task_id": "ticket-2"},
                {"task_id": None},
                {"org_id": "o"},
                {"project_id": "p"},
            )
        }
        self.assertEqual(len(keys), 5)
        self.assertEqual(action(arguments).key, action(arguments, run_id="run-2").key)

    def test_a_sub_agent_does_the_same_work_as_its_parent(self) -> None:
        arguments = {"order_id": "order-1", "amount_minor": 5000}
        parent = action(arguments, task_id=None)
        child = action(arguments, task_id=None, run_id="run-2", parent_run_id="run-1", root_run_id="run-1")
        self.assertEqual(parent.key, child.key)

    def test_requests_say_how_often_the_write_may_happen(self) -> None:
        arguments = {"order_id": "order-1", "amount_minor": 5000}

        def asked(*orders: str) -> int:
            requests = tuple(
                s.Request(f"r-{i}", "ticket", "create_refund", {"order_id": order, "amount_minor": 5000}, 1)
                for i, order in enumerate(orders)
            )
            return action(arguments, requests=requests).allowed

        self.assertEqual([asked("order-1", "order-1"), asked("order-1", "order-2"), asked()], [2, 1, 1])
        self.assertEqual(action(arguments).allowed, 1)

    def test_requests_say_how_often_with_this_content(self) -> None:
        def asked(amount: int, *requests: dict[str, Any]) -> tuple[int, int]:
            records = tuple(
                s.Request(f"r-{i}", "ticket", "create_refund", {"order_id": "order-1"} | fields, 1)
                for i, fields in enumerate(requests)
            )
            made = action({"order_id": "order-1", "amount_minor": amount}, requests=records)
            return made.allowed, made.allowed_same

        five, three, any_amount = {"amount_minor": 5}, {"amount_minor": 3}, dict[str, Any]()
        self.assertEqual(asked(5, five, five), (2, 2))
        self.assertEqual(asked(5, five, three), (2, 1))
        self.assertEqual(asked(6, five, five), (2, 0))
        self.assertEqual(asked(6, five, any_amount), (2, 1))
        self.assertEqual(asked(6), (1, 1))

    def test_the_target_is_the_same_for_other_work_only(self) -> None:
        arguments = {"order_id": "order-1", "amount_minor": 5000}
        ours = action(arguments)
        self.assertEqual(ours.target_key, action(arguments | {"amount_minor": 1}, task_id="t").target_key)
        self.assertNotEqual(ours.target_key, ours.key)
        for changes in ({"org_id": "o"}, {"project_id": "p"}):
            self.assertNotEqual(ours.target_key, action(arguments, **changes).target_key)
        self.assertNotEqual(ours.target_key, action(arguments | {"order_id": "order-2"}).target_key)

    def test_a_write_without_its_identity_has_no_key(self) -> None:
        with self.assertRaisesRegex(s.NoIdentity, "no order_id"):
            action({"amount_minor": 5000})


class PayloadTest(unittest.TestCase):
    def test_says_what_is_missing(self) -> None:
        payload = s.Payload.of({"order": {"email": "a@example.com", "id": 1}}, redact=("email",))
        self.assertEqual((payload.value, payload.removed), ({"order": {"id": 1}}, ("order.email",)))
        self.assertIs(s.Payload.of(object()).state, s.PayloadState.NOT_JSON)
        large = s.Payload.of("x" * 300_000)
        self.assertEqual((large.state, large.value), (s.PayloadState.TOO_LARGE, None))
        self.assertIsNotNone(large.sha256)


class FaultPlanTest(unittest.TestCase):
    def test_refuses_two_faults_on_one_call(self) -> None:
        first = s.FaultSpec("fault-1", s.FaultKind.SLOW, "search", on_call=1, times=3)
        s.FaultPlan(1, (first, s.FaultSpec("fault-2", s.FaultKind.SLOW, "search", on_call=4)))
        with self.assertRaisesRegex(s.ContractError, "same call to search"):
            s.FaultPlan(1, (first, s.FaultSpec("fault-2", s.FaultKind.SLOW, "search", on_call=3)))


class JsonSchemaTest(unittest.TestCase):
    def test_finds_what_is_wrong(self) -> None:
        schema = {**REFUND.input_schema, "additionalProperties": False}
        self.assertEqual(mismatches(schema, {"order_id": "order-1", "amount_minor": 1}), ())
        found = mismatches(schema, {"order_id": 1, "note": "x"})
        self.assertEqual(
            found,
            (
                "value.amount_minor is missing",
                "value.order_id must be string",
                "value.note is not a known field",
            ),
        )
        self.assertEqual(mismatches({"type": "integer"}, True), ("value must be integer",))

    def test_names_keywords_that_it_cannot_decide(self) -> None:
        schema = {"type": "object", "properties": {"a": {"oneOf": []}}, "format": "x"}
        self.assertEqual(unsupported(schema), ("oneOf",))


if __name__ == "__main__":
    unittest.main()
