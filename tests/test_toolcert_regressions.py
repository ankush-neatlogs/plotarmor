"""TOOL-016: each repeat needs its own evidence."""

from __future__ import annotations

import re
import time
import unittest
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from plotarmor.bench.trial import admission
from plotarmor.interfaces import ToolError
from plotarmor.runtime.tools import describe
from plotarmor.schema import (
    ContractError,
    Event,
    Message,
    Payload,
    ReadBack,
    RunEnded,
    RunOutcome,
    SideEffectKind,
    ToolCall,
    sha256_of,
)
from plotarmor.toolcert import Policy, ToolCertResult, assess, certify, open_points
from tests.toolcert_support import NOT_HERE, REFUND_DEF, Shop, certify_list, schema


class AdversarialTest(unittest.TestCase):
    def test_a_state_that_cannot_be_stored_stays_open(self) -> None:
        rows = {"r": Decimal("1")}

        def look(value: int) -> dict[str, int]:
            rows["r"] = Decimal("2")
            return {"value": value}

        tool = describe(look, {"side_effect": "read", "timeout_ms": 1000})
        result = certify(
            tool,
            environment="test",
            examples=[{"value": 1}],
            state=lambda: {"rows": [{"id": "r", "value": rows["r"]}]},
        )
        self.assertEqual(result.check("side_effect").status, "not_assessed", result.text())
        self.assertIn("value", result.check("side_effect").summary)

    def test_a_subscription_expiry_is_not_bookkeeping(self) -> None:
        subscriptions = {"A": datetime(2030, 1, 1), "B": datetime(2030, 1, 1)}

        def extend(user: str, days: int) -> dict[str, Any]:
            subscriptions[user] += __import__("datetime").timedelta(days=days)
            return {"user": user, "days": days}

        tool = describe(
            extend,
            {
                "side_effect": "write",
                "idempotency": "natural",
                "timeout_ms": 1000,
                "identity_fields": ("user",),
                "content_fields": ("days",),
                "output_schema": schema({"user": {"type": "string"}, "days": {"type": "integer"}}, ("user", "days")),
            },
        )
        result = certify(
            tool,
            environment="test",
            examples=[{"user": "A", "days": 30}, {"user": "B", "days": 30}],
            state=lambda: {"subscriptions": [{"id": user, "expires_at": value.isoformat()} for user, value in subscriptions.items()]},
        )
        self.assertEqual(result.check("idempotency").status, "not_met", result.text())

    def test_parallel_effects_without_a_count_stay_open(self) -> None:
        balance = {"A": 0, "B": 0}

        def credit(account: str, amount: int) -> dict[str, int]:
            if type(amount) is not int:
                raise ValueError("amount must be a whole number")
            time.sleep(0.01)
            balance[account] += amount
            return {"amount": amount}

        tool = describe(
            credit,
            {
                "side_effect": "write",
                "idempotency": "natural",
                "timeout_ms": 1000,
                "identity_fields": ("account",),
                "content_fields": ("amount",),
                "output_schema": schema({"amount": {"type": "integer"}}, ("amount",)),
            },
        )
        result = certify(
            tool,
            environment="test",
            examples=[{"account": "A", "amount": 1}, {"account": "B", "amount": 1}],
            state=lambda: {"accounts": [{"id": name, "balance": value} for name, value in balance.items()]},
        )
        self.assertEqual(result.check("idempotency").status, "not_met", result.text())

    def test_a_tool_that_copies_and_changes_its_argument_stays_certified(self) -> None:
        def mail(message: dict[str, Any]) -> dict[str, bool]:
            message["items"].append("seen")
            return {"ok": True}

        tool = describe(
            mail,
            {
                "side_effect": "read",
                "timeout_ms": 1000,
                "output_schema": schema({"ok": {"type": "boolean"}}, ("ok",)),
                "not_applicable": NOT_HERE,
            },
        )
        result = certify(tool, environment="test", examples=[{"message": {"items": ["a"]}}], state=lambda: {})
        self.assertTrue(result.certified, result.text())


class RepeatTest(unittest.TestCase):
    def test_an_empty_key_writes_twice_even_when_a_number_holds(self) -> None:
        shop = Shop()
        rules = REFUND_DEF.input_schema
        fields = {**rules["properties"], "key": {"type": "string", "minLength": 1}}

        def refund(order_id: str, amount: int, key: Any = None) -> Any:
            return shop.create_refund(order_id, amount, str(key) if key else None)

        result = shop.certify(refund, define={"input_schema": {**rules, "properties": fields}})
        self.assertEqual(result.check("schema").status, "not_met", result.text())
        self.assertIn("key too short", result.check("schema").summary)

    def test_a_key_must_hold_for_another_value_of_an_enum(self) -> None:
        shop = Shop()
        rules = REFUND_DEF.input_schema
        fields = {**rules["properties"], "amount": {"type": "integer", "enum": [1, 3]}}

        def refund(order_id: str, amount: int, key: str | None = None) -> Any:
            shop.check(order_id, amount, key)
            if amount not in (1, 3):
                raise ToolError("bad_input", "send 1 or 3")
            return shop.create_refund(order_id, amount, key and f"{key}:{amount}")

        result = shop.certify(
            refund,
            define={"input_schema": {**rules, "properties": fields}},
            examples=[{"order_id": order, "amount": 1} for order in ("order-1", "order-2")],
        )
        self.assertEqual(result.check("idempotency").status, "not_met", result.text())

    def balances(
        self, *, start: int = 0, last_only: bool = False, wrong_retry: bool = False, decimal: bool = False
    ) -> ToolCertResult:
        balances = {"A": start, "B": start}
        last = None

        def credit(account: str, amount: int) -> dict:
            nonlocal last
            if account not in balances or type(amount) is not int:
                raise ValueError("send an account and a whole amount")
            if start or last_only:
                if not last_only or last != account:
                    balances[account] += amount
            elif wrong_retry and account == "A" and balances[account] == amount == 1:
                return {"amount": 99}
            else:
                balances[account] = amount
            last = account
            return {"amount": float(amount) if decimal and account == "A" and amount == 3 else amount}

        tool = describe(
            credit,
            {
                "side_effect": "write",
                "idempotency": "natural",
                "timeout_ms": 1000,
                "identity_fields": "account",
                "content_fields": "amount",
                "output_schema": schema({"amount": {"type": "integer"}}, ("amount",)),
                "not_applicable": NOT_HERE,
            },
        )
        examples = [("A", 1), ("B", 1)]
        if decimal:
            examples.extend([("A", 2), ("A", 3)])
        result = certify(
            tool,
            environment="sandbox",
            examples=[{"account": a, "amount": n} for a, n in examples],
            state=lambda: {"accounts": [{"id": a, "balance": n} for a, n in balances.items()]},
            now_ms=lambda: 0,
            wait_ms=lambda _: None,
        )
        result.verify()
        return result

    def test_a_large_balance_is_not_a_timestamp(self) -> None:
        result = self.balances(start=10**9)
        self.assertEqual(result.check("idempotency").status, "not_met", result.text())

    def test_a_second_credit_to_an_existing_account_after_another_account(self) -> None:
        result = self.balances(last_only=True)
        self.assertEqual(result.check("idempotency").status, "not_met", result.text())

    def test_a_retry_must_answer_for_the_amount_sent(self) -> None:
        result = self.balances(wrong_retry=True)
        self.assertEqual(result.check("output").status, "not_met", result.text())
        self.assertIn("99", result.check("output").summary)

    def test_all_examples_about_the_same_account_are_tried(self) -> None:
        result = self.balances(decimal=True)
        self.assertEqual(result.check("output").status, "not_met", result.text())
        self.assertIn("3.0", result.check("output").summary)

    def test_key_age_includes_the_time_spent_on_other_probes(self) -> None:
        for lifetime, expected in ((100, "met"), (99, "not_met")):
            with self.subTest(lifetime=lifetime):
                shop = Shop()
                created: dict[str, int] = {}

                def refund(order_id: str, amount: int, key: str | None = None) -> Any:
                    if key is not None and shop.now - created.setdefault(key, shop.now) > lifetime:
                        shop.keys.pop(key, None)
                    return shop.create_refund(order_id, amount, key)

                result = shop.certify(refund, key_lasts_ms=100, define={"read_back": ReadBack(settle_ms=1)})
                self.assertEqual(result.check("idempotency").status, expected, result.text())

    def test_a_late_key_call_is_evidence_when_the_key_holds(self) -> None:
        result = Shop().certify(key_lasts_ms=1, define={"read_back": ReadBack(settle_ms=2)})
        self.assertEqual(result.check("idempotency").status, "met", result.text())


class InterfaceTest(unittest.TestCase):
    def read(self, function: Any, example: Any, output: Any, **settings: Any) -> ToolCertResult:
        tool = describe(
            function,
            {
                "side_effect": "read",
                "timeout_ms": 1000,
                "output_schema": output,
                "not_applicable": {k: v for k, v in NOT_HERE.items() if k != "auth" or not settings},
            },
        )
        result = certify(
            tool,
            environment="sandbox",
            examples=[{"n": example}],
            state=lambda: {},
            now_ms=lambda: 0,
            wait_ms=lambda _: None,
            **settings,
        )
        result.verify()
        return result

    @staticmethod
    def answer(n: int) -> dict:
        if type(n) is not int:
            raise ValueError("send a number")
        return {"x": 1.0}

    def test_python_rejects_the_call_before_the_credential_hook_can_run(self) -> None:
        auth = {case: lambda: True for case in ("missing", "wrong", "expired", "no_permission")}
        result = self.read(self.answer, 1, {"type": "object"}, auth=auth)
        for check in ("auth", "permissions"):
            with self.subTest(check=check):
                self.assertEqual(result.check(check).status, "not_assessed", result.text())
                self.assertIn("hook", result.check(check).summary)

    def test_a_decimal_in_an_additional_field(self) -> None:
        result = self.read(self.answer, 1, {"type": "object", "additionalProperties": {"type": "integer"}})
        self.assertEqual(result.check("output").status, "not_met", result.text())
        self.assertIn("result.x", result.check("output").summary)

    def test_each_complete_alternative_can_allow_the_decimal(self) -> None:
        whole = schema({"x": {"type": "integer"}}, ("x",))
        number = schema({"x": {"type": "number"}}, ("x",))
        for options in ([whole, number], [number, whole], [whole, True]):
            with self.subTest(options=options):
                result = self.read(self.answer, 1, {"anyOf": options})
                self.assertTrue(result.certified, result.text())

    def test_a_number_in_an_unmatched_alternative_does_not_allow_the_decimal(self) -> None:
        whole = schema({"x": {"type": "integer"}}, ("x",))
        number = schema({"x": {"type": "number"}, "more": {"type": "string"}}, ("x", "more"))
        result = self.read(self.answer, 1, {"anyOf": [number, whole]})
        self.assertEqual(result.check("output").status, "not_met", result.text())

    def test_the_suggested_checks_work_when_pasted(self) -> None:
        def many(n: list[int]) -> bool:
            return True

        def either(n: int | str) -> bool:
            return True

        for function, good, bad in (
            (many, [[1], []], [["1"], [True], [1.5], "x"]),
            (either, [1, "x"], [[], True, 1.5]),
        ):
            with self.subTest(function=function.__name__):
                result = self.read(function, good[0], {"type": "boolean"})
                lines = [line for text in result.check("schema").missing for line in re.findall(r"`([^`]+)`", text)]
                self.assertTrue(lines, result.text())
                source = "def repaired(n):\n" + "".join(f"    {line}\n" for line in lines) + "    return n"
                namespace: dict[str, Any] = {}
                exec(source, namespace)  # noqa: S102 - the test pastes the report into its own function
                for value in good:
                    self.assertEqual(namespace["repaired"](value), value)
                for value in bad:
                    with self.assertRaises(ValueError):
                        namespace["repaired"](value)


def note(event: Event) -> dict[str, Any]:
    return event.body.content.value if isinstance(event.body, Message) else {}


def with_note(event: Event, **changes: Any) -> Event:
    assert isinstance(event.body, Message)
    return replace(event, body=replace(event.body, content=Payload.of({**note(event), **changes})))


class EvidenceTest(unittest.TestCase):
    def refresh_all(self, events: tuple[Event, ...]) -> tuple[Event, ...]:
        events = tuple(replace(event, seq=index) for index, event in enumerate(events, 1))
        opening = note(events[1])
        context = events[0].body.context
        tool = events[0].body.tools[0]
        agent = replace(context.agent, config_sha256=sha256_of([tool.digest(), opening]))
        start = replace(events[0], body=replace(events[0].body, context=replace(context, agent=agent)))
        events = (start, *events[1:])
        events = tuple(replace(event, seq=index) for index, event in enumerate(events, 1))
        evidence = sha256_of([event.to_dict() for event in events[:-2]])
        summary = with_note(events[-2], events_before=len(events) - 2, evidence_sha256=evidence)
        return (*events[:-2], summary, events[-1])

    def assert_not_admissible(self, result: ToolCertResult, events: tuple[Event, ...]) -> None:
        changed = ToolCertResult.of(self.refresh_all(events))
        self.assertFalse(changed.admissible(), changed.text())
        self.assertEqual(admission([changed], sha256_of([result.tool.to_dict()])), "not_assessed")

    def test_complete_evidence_is_required_for_admission(self) -> None:
        result = Shop().certify()
        events = result.events
        late = [index for index, event in enumerate(events) if note(event).get("probe") == "late"]
        start, stop = late[0], late[1]
        before = next(index for index, event in enumerate(events) if event.body.kind == "effects_before")
        answer = next(index for index, event in enumerate(events) if event.body.kind == "tool_result")
        answers = [index for index, event in enumerate(events) if event.body.kind == "tool_result"]
        observed = next(index for index, event in enumerate(events) if "observed" in note(event))
        mutations: dict[str, tuple[Event, ...]] = {
            "drop late probe": events[:start] + events[stop:],
            "drop effects_before": events[:before] + events[before + 1 :],
            "delete observed fact": (
                *events[:observed],
                with_note(events[observed], observed={key: value for key, value in note(events[observed])["observed"].items() if key != "answers"}),
                *events[observed + 1 :],
            ),
            "delete record": events[:answer] + events[answer + 1 :],
            "replace evidence": (
                *events[: answers[0]],
                replace(events[answers[0]], body=events[answers[1]].body),
                *events[answers[0] + 1 :],
            ),
        }
        planned = note(events[1])["planned"]
        for field in ("calls", "effects", "max_effects", "requests"):
            mutations[f"drop plan {field}"] = (
                events[0],
                with_note(events[1], planned={key: value for key, value in planned.items() if key != field}),
                *events[2:],
            )
        for name, changed in mutations.items():
            with self.subTest(name):
                self.assert_not_admissible(result, changed)
        renumbered = list(events)
        renumbered[2] = replace(renumbered[2], seq=renumbered[2].seq + 1)
        self.assertFalse(ToolCertResult.of(tuple(renumbered)).admissible())

    def test_tool_replacement_and_good_evidence_replacement_do_not_admit(self) -> None:
        result = Shop().certify()
        replacement = replace(result.tool, timeout_ms=result.tool.timeout_ms + 1)
        start = result.events[0]
        changed_start = replace(start, body=replace(start.body, tools=(replacement,)))
        changed = ToolCertResult.of(self.refresh_all((changed_start, *result.events[1:])))
        self.assertTrue(changed.admissible(), changed.text())
        self.assertEqual(admission([changed], sha256_of([result.tool.to_dict()])), "not_assessed")
        broken_tool = replace(result.tool, timeout_ms=result.tool.timeout_ms + 2)
        self.assertEqual(admission([result], sha256_of([broken_tool.to_dict()])), "not_assessed")

    def test_a_v1_result_never_establishes_admission(self) -> None:
        result = Shop().certify()
        opening = note(result.events[1])
        prior = replace(result.events[1], body=replace(result.events[1].body, content=Payload.of({**opening, "format": "plotarmor.toolcert-events/v1"})))
        old = ToolCertResult.of((result.events[0], prior, *result.events[2:]))
        self.assertFalse(old.admissible(), old.text())
        self.assertEqual(admission([old], sha256_of([result.tool.to_dict()])), "not_assessed")

    def assert_incomplete(self, result: ToolCertResult, events: tuple[Event, ...]) -> None:
        replay = ToolCertResult.of(events)
        self.assertEqual(replay.status, "not_assessed", replay.text())
        self.assertEqual(assess(events), replay.checks)
        ToolCertResult.from_dict(replay.to_dict()).verify()
        with self.assertRaises(ContractError):
            replace(result, events=events).verify()

    def test_read_back_alone_cannot_rule_out_a_deletion(self) -> None:
        result = Shop().certify(
            state=None,
            define={"side_effect": SideEffectKind.WRITE},
            policy=Policy((SideEffectKind.WRITE,), ("refunds:write",)),
        )
        self.assertEqual(result.check("read_back").status, "met", result.text())
        self.assertEqual(result.check("side_effect").status, "not_assessed", result.text())
        self.assertFalse(result.certified)

    def test_the_final_look_fails_before_it_can_report_state(self) -> None:
        shop = Shop()

        def state() -> Any:
            if shop.now:
                raise RuntimeError("no state after the wait")
            return shop.state()

        result = shop.certify(state=state)
        end = result.events[-1].body
        self.assertIsInstance(end, RunEnded)
        self.assertEqual(end.outcome, "failed")
        self.assertEqual(result.check("timeout").status, "not_assessed", result.text())
        self.assertIn("state", result.check("timeout").summary)
        self.assertFalse(result.certified)
        self.assertEqual(assess(result.events), result.checks)

    def test_a_cancelled_run_cannot_pass_even_with_every_call(self) -> None:
        result = Shop().certify()
        end = replace(result.events[-1], body=RunEnded(RunOutcome.CANCELLED))
        self.assert_incomplete(result, (*result.events[:-1], end))

    def test_a_prefix_cannot_prove_the_old_key_or_the_last_look(self) -> None:
        result = Shop().certify(key_lasts_ms=100)
        self.assertTrue(result.certified, result.text())
        events = result.events
        cuts = [i for i, event in enumerate(events) if note(event).get("probe") in ("again_later", "late")]
        self.assertGreaterEqual(len(cuts), 3)
        for cut in (*cuts, len(events) - 1):
            with self.subTest(cut=cut):
                self.assert_incomplete(result, events[:cut])

    def test_a_slow_hook_that_never_ran_proves_nothing(self) -> None:
        result = Shop().certify(slow=lambda: True)
        self.assertEqual(result.check("timeout").status, "not_assessed", result.text())

    def test_a_repeat_with_other_content_needs_a_second_allowed_value(self) -> None:
        rules = REFUND_DEF.input_schema
        amount = {"anyOf": [{"const": 100}, {"const": 200}]}
        fields = {**rules["properties"], "amount": amount}
        result = Shop().certify(define={"input_schema": {**rules, "properties": fields}})
        self.assertEqual(result.check("idempotency").status, "not_assessed", result.text())
        self.assertIn("other content", result.check("idempotency").summary)

    def renumber(self, events: tuple[Event, ...]) -> tuple[Event, ...]:
        """Repair the outer record so a missing or substituted request must fail on its own."""
        events = tuple(replace(event, seq=i) for i, event in enumerate(events, 1))
        evidence = sha256_of([event.to_dict() for event in events[:-2]])
        summary = with_note(events[-2], events_before=len(events) - 2, evidence_sha256=evidence)
        return (*events[:-2], summary, events[-1])

    def test_a_missing_probe_is_still_missing_after_events_get_new_sequence_numbers(self) -> None:
        result = Shop().certify(key_lasts_ms=100)
        events = result.events
        steps = [i for i, event in enumerate(events) if "probe" in note(event)]
        for start, stop in zip(steps, [*steps[1:], len(events) - 2], strict=True):
            with self.subTest(probe=note(events[start])["probe"], start=start):
                partial = events[:start] + events[stop:]
                self.assert_incomplete(result, self.renumber(partial))

    def test_deleting_a_probe_and_shortening_the_plan_cannot_certify(self) -> None:
        result = Shop().certify()
        self.assertTrue(result.certified, result.text())
        events = result.events
        invalid = [i for i, event in enumerate(events) if note(event).get("probe") == "invalid"]
        start, stop = invalid[1:3]
        planned = note(events[1])["planned"]
        shorter = {**planned, "probes": planned["probes"][1:]}
        for plan in (shorter, {**shorter, "calls": planned["calls"] - 1}):
            with self.subTest(calls=plan["calls"]):
                opening = with_note(events[1], planned=plan)
                partial = (events[0], opening, *events[2:start], *events[stop:])
                self.assert_incomplete(result, self.renumber(partial))

    def test_one_invalid_call_cannot_stand_in_for_another_for_the_same_field(self) -> None:
        result = Shop().certify()
        events = result.events
        wrong = [
            i for i, event in enumerate(events)
            if note(event).get("field") == "amount" and note(event).get("probe") == "invalid"
        ]
        first, second, end = wrong[1:4]
        copied = events[:second] + events[first:second] + events[end:]
        self.assertEqual(len(copied), len(events))
        self.assert_incomplete(result, self.renumber(copied))
        source = next(e.body for e in events[first:second] if isinstance(e.body, ToolCall))
        index = next(i for i in range(second, end) if isinstance(events[i].body, ToolCall))
        duplicate = replace(events[index], body=replace(source, call_id=events[index].body.call_id))
        copied = (*events[:index], duplicate, *events[index + 1 :])
        self.assert_incomplete(result, self.renumber(copied))
        substitution = with_note(events[second], **note(events[first]))
        self.assert_incomplete(result, self.renumber((*copied[:second], substitution, *copied[second + 1 :])))

    def test_a_relabelled_probe_cannot_agree_with_a_changed_plan(self) -> None:
        result = Shop().certify()
        events = result.events
        index = next(i for i, event in enumerate(events) if note(event).get("probe") == "rate_limited")
        planned = note(events[1])["planned"]
        probes = ["invalid" if name == "rate_limited" else name for name in planned["probes"]]
        opening = with_note(events[1], planned={**planned, "probes": probes})
        renamed = with_note(events[index], probe="invalid", field="amount")
        changed = (events[0], opening, *events[2:index], renamed, *events[index + 1 :])
        self.assert_incomplete(result, self.renumber(changed))

    def test_a_probe_needs_its_original_request_and_identity(self) -> None:
        result = Shop().certify()
        events = result.events
        index = next(i for i, event in enumerate(events) if note(event).get("probe") == "repeat")
        for change in ({"identity": {"order_id": "other"}}, {"identity_number": 1}, {"about": "another call"}):
            with self.subTest(change=change):
                altered = with_note(events[index], **change)
                self.assert_incomplete(result, self.renumber((*events[:index], altered, *events[index + 1 :])))
        planned = note(events[1])["planned"]
        for field in ("calls", "effects", "max_effects"):
            with self.subTest(field=field):
                opening = with_note(events[1], planned={**planned, field: planned[field] + 1})
                self.assert_incomplete(result, self.renumber((events[0], opening, *events[2:])))

    def test_the_final_look_is_once_per_identity(self) -> None:
        result = Shop().certify()
        events = result.events
        first, second, *_ = [i for i, event in enumerate(events) if note(event).get("probe") == "late"]
        extra = events[:second] + events[first:second] + events[second:]
        self.assert_incomplete(result, self.renumber(extra))
        changed = with_note(events[second], identity=note(events[first])["identity"])
        self.assert_incomplete(result, self.renumber((*events[:second], changed, *events[second + 1 :])))

    def test_a_page_needs_the_cursor_from_the_previous_answer(self) -> None:
        result = certify_list()
        self.assertTrue(result.certified, result.text())
        events = result.events
        start = next(i for i, event in enumerate(events) if note(event).get("probe") == "pages")
        calls = [i for i in range(start, len(events)) if isinstance(events[i].body, ToolCall)]
        index = calls[1]
        body = events[index].body
        changed = replace(events[index], body=replace(body, arguments=events[calls[0]].body.arguments))
        self.assert_incomplete(result, self.renumber((*events[:index], changed, *events[index + 1 :])))

    def test_one_call_cannot_supply_another_calls_observation(self) -> None:
        result = Shop().certify()
        events = result.events
        index = next(i for i, event in enumerate(events) if "observed" in note(event))
        observed = note(events[index])["observed"]
        answer = observed["answers"][0]
        for answers in ([answer, answer], [dict(answer, call_id="call-2")], [dict(answer, unfinished=True)]):
            with self.subTest(answers=answers):
                changed = with_note(events[index], observed={**observed, "answers": answers})
                self.assert_incomplete(result, self.renumber((*events[:index], changed, *events[index + 1 :])))

    def test_an_extra_or_duplicate_result_cannot_replace_the_original(self) -> None:
        result = Shop().certify()
        events = result.events
        for kind in ("tool_result", "effects_before", "effects_read"):
            with self.subTest(kind=kind):
                index = next(i for i, event in enumerate(events) if event.body.kind == kind)
                self.assert_incomplete(result, self.renumber((*events[:index], events[index], *events[index:])))

    def test_even_an_uncited_observation_must_belong_to_this_run(self) -> None:
        result = Shop().certify()
        events = result.events
        index = next(i for i, event in enumerate(events) if "observed" in note(event))
        changed = {**note(events[index])["observed"], "ran": not note(events[index])["observed"]["ran"]}
        replacement = with_note(events[index], observed=changed)
        self.assert_incomplete(result, (*events[:index], replacement, *events[index + 1 :]))

    def test_a_probe_needs_its_call_answer_and_observations(self) -> None:
        result = Shop().certify()
        events = result.events
        start = next(i for i, event in enumerate(events) if note(event).get("probe") == "again_later")
        stop = next(i for i, event in enumerate(events) if i > start and "probe" in note(event))
        for index in range(start + 1, stop):
            with self.subTest(kind=events[index].body.kind):
                partial = events[:index] + events[index + 1 :]
                self.assert_incomplete(result, self.renumber(partial))

    def test_a_partial_observation_cannot_prove_what_the_call_did(self) -> None:
        result = Shop().certify()
        events = result.events
        start = next(i for i, event in enumerate(events) if note(event).get("probe") == "again_later")
        index = next(i for i, event in enumerate(events) if i > start and "observed" in note(event))
        event = events[index]
        observed = note(event)["observed"]
        for field in ("answers", "changed", "ran", "found"):
            with self.subTest(field=field):
                kept = {k: v for k, v in observed.items() if k != field}
                partial = replace(event, body=replace(event.body, content=Payload.of({"observed": kept})))
                self.assert_incomplete(result, (*events[:index], partial, *events[index + 1 :]))

    def test_a_skipped_edge_cannot_pass_even_when_the_other_calls_work(self) -> None:
        shop = Shop()
        rules = REFUND_DEF.input_schema
        fields = {**rules["properties"], "amount": {"type": "integer", "minimum": 1, "maximum": 1000}}

        def refund(order_id: str, amount: int, key: Any = None) -> Any:
            if isinstance(amount, int) and amount > 1000:
                raise ToolError("bad_input", "too much")
            return shop.create_refund(order_id, amount, str(key) if key is not None else None)

        result = shop.certify(refund, define={"input_schema": {**rules, "properties": fields}}, max_effects=6)
        self.assertTrue(any("edge" in note(e).get("left_out", []) for e in result.events))
        self.assertFalse(result.certified, result.text())
        self.assertEqual(result.check("schema").status, "not_assessed", result.text())

    def test_an_old_plan_with_only_probe_names_is_not_proof(self) -> None:
        result = Shop().certify()
        events = result.events
        self.assertEqual(note(events[1])["format"], "plotarmor.toolcert-events/v2")
        planned = {name: value for name, value in note(events[1])["planned"].items() if name != "requests_sha256"}
        opening = with_note(events[1], planned=planned)
        self.assert_incomplete(result, self.renumber((events[0], opening, *events[2:])))
        unknown = with_note(events[1], format="plotarmor.toolcert-events/unknown")
        with self.assertRaises(ContractError):
            ToolCertResult.of((events[0], unknown, *events[2:]))

    def test_a_missing_answer_field_is_not_an_observation(self) -> None:
        result = Shop().certify()
        events = result.events
        index = next(i for i, event in enumerate(events) if "observed" in note(event))
        observed = note(events[index])["observed"]
        for answers in (None, [None], [dict(observed["answers"][0], problems=None)]):
            with self.subTest(answers=answers):
                replacement = with_note(events[index], observed={**observed, "answers": answers})
                self.assert_incomplete(result, self.renumber((*events[:index], replacement, *events[index + 1 :])))

    def test_an_old_reader_must_not_accept_the_new_probes(self) -> None:
        shop = Shop()

        def forget(order_id: str, amount: int, key: str | None = None) -> Any:
            if len(shop.keys) > 1:
                del shop.keys[next(iter(shop.keys))]
            return shop.create_refund(order_id, amount, key)

        result = shop.certify(forget)
        self.assertEqual(result.check("idempotency").status, "not_met", result.text())
        events = result.events
        opening = events[1].body
        self.assertNotEqual(note(events[1])["format"], "plotarmor.toolcert-events/v1")
        old = {**note(events[1]), "format": "plotarmor.toolcert-events/v1"}
        old["planned"] = {k: old["planned"][k] for k in ("calls", "effects", "max_effects")}
        prior = replace(events[1], body=replace(opening, content=Payload.of(old)))
        old_events = (events[0], prior, *events[2:])
        replay = ToolCertResult.of(old_events)
        self.assertEqual(replay.status, "not_assessed", replay.text())
        with self.assertRaisesRegex(ContractError, "Run ToolCert again"):
            replay.verify()


class OpenPointsTest(unittest.TestCase):
    def test_open_points_have_fixed_ids_and_do_not_change_events(self) -> None:
        from plotarmor.runtime.tools import describe

        users = {"u1": {"plan": "free"}, "u2": {"plan": "free"}}

        def set_plan(user_id: str, plan: str) -> dict[str, str]:
            if user_id == "u1":
                users[user_id]["plan"] = plan
            return {"user_id": user_id, "plan": plan}

        tool = describe(
            set_plan,
            {
                "side_effect": "write",
                "idempotency": "natural",
                "timeout_ms": 1000,
                "identity_fields": "user_id",
                "content_fields": "plan",
                "output_schema": schema(
                    {"user_id": {"type": "string"}, "plan": {"type": "string"}},
                    ("user_id", "plan"),
                ),
                "not_applicable": NOT_HERE,
            },
        )
        result = certify(
            tool,
            environment="sandbox",
            examples=[{"user_id": "u1", "plan": "pro"}, {"user_id": "u2", "plan": "pro"}],
            state=lambda: {"users": [{"id": name, **value} for name, value in users.items()]},
        )
        before = tuple(event.to_dict() for event in result.events)
        points = open_points(result.events)
        self.assertEqual(
            {(point.check, point.id) for point in points},
            {("schema", "needs_input_check"), ("idempotency", "needs_second_example")},
        )
        self.assertEqual(
            [point.code for point in points if point.id == "needs_input_check"],
            [
                'if type(user_id) is not str: raise ValueError("user_id must be text")',
                'if type(plan) is not str: raise ValueError("plan must be text")',
            ],
        )
        self.assertEqual(before, tuple(event.to_dict() for event in result.events))

    def test_open_points_names_state_and_old_folders(self) -> None:
        result = certify_list(define={"side_effect": "unknown"}, state=None)
        points = open_points(result.events)
        self.assertEqual(len(points), len({(point.check, point.tool, point.id) for point in points}))
        self.assertIn("needs_state", {point.id for point in points})

        opening = result.events[1].body
        old = {**note(result.events[1]), "format": "plotarmor.toolcert-events/v1"}
        old["planned"] = {key: old["planned"][key] for key in ("calls", "effects", "max_effects")}
        prior = replace(result.events[1], body=replace(opening, content=Payload.of(old)))
        old_events = (result.events[0], prior, *result.events[2:])
        old_points = open_points(old_events)
        self.assertTrue(old_points)
        self.assertEqual({point.id for point in old_points}, {"not_examined"})
