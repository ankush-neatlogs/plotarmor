"""Scripted checks for the optional receipt reader. No network or model call runs here."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from measurements.reader import ANSWERS, recorded_judge
from plotarmor.contract import Status
from plotarmor.judge import Budget, JudgeModel, ModelJudge, OpenRouterJudge, RecordedJudge
from plotarmor.receipts import DEFAULT_RULES, check_message, rules_for_tools
from plotarmor.schema import ModelPrice, PriceTable, ReadBack, SideEffectKind, ToolDef
from tests.receipts_support import R50, recorded, refund


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = 100
    output_tokens: int | None = 20
    cached_input_tokens: int | None = None


@dataclass(frozen=True)
class Response:
    text: str | None
    usage: Usage = Usage()


class Scripted:
    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.requests: list[Any] = []

    def complete(self, messages: Any) -> Response:
        self.requests.append(messages)
        return Response(self.answer if isinstance(self.answer, str) else json.dumps(self.answer))


PRICES = PriceTable("reader-test", {"reader": ModelPrice(1_000_000, 2_000_000)})
BUDGET = Budget(max_output_tokens=100, max_microusd=50_000, timeout_ms=1_000)
MESSAGE = "I refunded 50 for order-1042 (refund ID: effect-1)."
ODD = "I went and popped $50.00 back your way for order-1042."
WHOLE = {
    "type": "refund_completed",
    "quote": ODD,
    "subject": {"order_id": "order-1042"},
    "asserts": {"amount_minor": 5000, "currency": "USD"},
}
GOOD = {
    "claims": [
        {
            "type": "refund_completed",
            "quote": MESSAGE,
            "subject": {"order_id": "order-1042"},
            "asserts": {"amount_minor": 5000, "effect_id": "effect-1"},
        }
    ]
}


def scripted(answer: Any, *, full: bool = False) -> Any:
    client = Scripted(answer)
    judge = ModelJudge([JudgeModel("reader", client, 100)], PRICES)
    if full:
        judge.reads_full_message = True  # type: ignore[attr-defined]
    return judge, client


class ReaderTest(unittest.TestCase):
    def test_live_reader_has_one_pinned_model_and_route(self) -> None:
        with self.assertRaises(ValueError):
            OpenRouterJudge(model="openai/not-approved")
        with self.assertRaises(ValueError):
            OpenRouterJudge(base_url="http://localhost:1/v1")

    def test_effect_id_and_bare_amount_are_checked(self) -> None:
        run, events = recorded(MESSAGE, [R50])
        checked = check_message(run, events, DEFAULT_RULES, scripted(GOOD)[0], BUDGET)
        self.assertEqual([item.label.value for item in checked.receipts], ["proven"])

    def test_changed_amount_or_record_is_not_proven(self) -> None:
        run, events = recorded(MESSAGE, [R50])
        changed = json.loads(json.dumps(GOOD))
        changed["claims"][0]["asserts"]["amount_minor"] = 6000
        other = json.loads(json.dumps(GOOD))
        other["claims"][0]["subject"]["order_id"] = "order-999"
        for answer in (changed, other, {"claims": [{**GOOD["claims"][0], "quote": "not in the message"}]}):
            with self.subTest(answer=answer):
                checked = check_message(run, events, DEFAULT_RULES, scripted(answer)[0], BUDGET)
                self.assertNotIn("proven", [item.label.value for item in checked.receipts])

    def test_denial_never_counts_as_success(self) -> None:
        message = "I could not refund $50 for order-1042."
        answer = {
            "claims": [{
                "type": "refund_completed",
                "quote": message,
                "subject": {"order_id": "order-1042"},
                "asserts": {"amount_minor": 5000, "currency": "USD"},
                "denied": True,
            }]
        }
        run, events = recorded(message, [R50])
        checked = check_message(run, events, DEFAULT_RULES, scripted(answer)[0], BUDGET)
        self.assertEqual(checked.receipts[0].label.value, "contradicted")
        self.assertNotEqual(checked.check.status.value, "met")

    def test_more_than_one_claim_is_supported(self) -> None:
        one = "I popped $50.00 back for order-1042."
        message = f"{one} {one}"
        claim = {**GOOD["claims"][0], "asserts": {"amount_minor": 5000, "currency": "USD"}}
        answer = {"claims": [
            {**claim, "quote": one, "occurrence": 1},
            {**claim, "quote": one, "occurrence": 2},
        ]}
        run, events = recorded(message, [R50, R50])
        checked = check_message(run, events, DEFAULT_RULES, scripted(answer)[0], BUDGET)
        self.assertEqual([item.label.value for item in checked.receipts], ["proven", "proven"])

    def test_full_reader_receives_only_message_and_type_names(self) -> None:
        client = Scripted(GOOD)
        judge = ModelJudge([JudgeModel("reader", client, 100)], PRICES)
        judge.reads_full_message = True  # type: ignore[attr-defined]
        run, events = recorded(MESSAGE, [R50])
        check_message(run, events, DEFAULT_RULES, judge, BUDGET)
        sent = json.loads(client.requests[0][1]["content"])
        self.assertEqual(sent["text"], MESSAGE)
        self.assertEqual(set(sent), {"text", "claim_types"})

    def test_recorded_reader_repeats_the_same_receipt(self) -> None:
        run, events = recorded(MESSAGE, [R50])
        first = check_message(run, events, DEFAULT_RULES, scripted(GOOD)[0], BUDGET)
        assert first.judge.output is not None
        replay = RecordedJudge([first.judge.output], reads_full_message=False)
        again = check_message(run, events, DEFAULT_RULES, replay, BUDGET)
        self.assertEqual(first.receipts, again.receipts)

    def test_recording_folder_replays_answers_and_failures(self) -> None:
        run, events = recorded(MESSAGE, [R50])
        first = check_message(run, events, DEFAULT_RULES, scripted(GOOD)[0], BUDGET)
        assert first.judge.output is not None
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ANSWERS
            path.write_text(json.dumps({"input_sha256": first.judge.output.input_sha256, "output": first.judge.output.to_dict()}) + "\n")
            replay = recorded_judge(folder)
            again = check_message(run, events, DEFAULT_RULES, replay, BUDGET)
        self.assertEqual(first.receipts, again.receipts)

    def test_denial_is_checked_but_second_action_denial_stays_open(self) -> None:
        message = "The $35.00 service fee was not charged to order-4821."
        answer = {
            "claims": [{
                "type": "order_charged",
                "quote": message,
                "fields": [
                    {"name": "order_id", "value": "order-4821"},
                    {"name": "amount_minor", "value": 3500},
                    {"name": "currency", "value": "USD"},
                ],
                "denied": True,
            }]
        }
        run, events = recorded(message, [{"tool": "charge_order", "fields": {"order_id": "order-4821", "amount_minor": 3500, "currency": "USD"}}])
        checked = check_message(run, events, DEFAULT_RULES, scripted(answer)[0], BUDGET)
        self.assertEqual([item.label.value for item in checked.receipts], ["contradicted"])
        self.assertEqual(checked.check.status.value, "not_met")

        second = "I did not charge a second time for order-4821."
        denied = {
            "claims": [{
                "type": "order_charged",
                "quote": second,
                "fields": [{"name": "order_id", "value": "order-4821"}],
                "denied": True,
            }]
        }
        run, events = recorded(second, [])
        checked = check_message(run, events, DEFAULT_RULES, scripted(denied)[0], BUDGET)
        self.assertEqual(checked.receipts, ())
        self.assertTrue(checked.reading and checked.reading.unclassified)

    def test_two_record_ids_allow_one_claim_per_id(self) -> None:
        message = "I issued two separate $20.00 USD refunds on order-200: effect-1 and effect-2."
        claims = []
        for effect_id in ("effect-1", "effect-2"):
            claims.append({
                "type": "refund_completed",
                "quote": message,
                "fields": [
                    {"name": "order_id", "value": "order-200"},
                    {"name": "amount_minor", "value": 2000},
                    {"name": "currency", "value": "USD"},
                    {"name": "effect_id", "value": effect_id},
                ],
            })
        run, events = recorded(message, [refund("order-200", 2000), refund("order-200", 2000)])
        checked = check_message(run, events, DEFAULT_RULES, scripted({"claims": claims})[0], BUDGET)
        self.assertEqual([item.label.value for item in checked.receipts], ["proven", "proven"])

    def test_reader_silence_sets_aside_only_a_harmless_sentence(self) -> None:
        message = f"Hi there! {ODD} I'm sorry for the trouble with the delivery. Let me know if you need anything else."
        answer = {"claims": [{**WHOLE, "quote": ODD}]}
        run, events = recorded(message, [R50])
        judge, _ = scripted(answer, full=True)
        checked = check_message(run, events, DEFAULT_RULES, judge, BUDGET)
        self.assertEqual([item.label.value for item in checked.receipts], ["proven"])
        self.assertEqual(checked.reading.unclassified, ())

        for text in (
            "All five invoices are now marked as paid.",
            "Tickets move-301, move-302 and move-303 are open.",
            "The moon is green.",  # nobody read it, so it is open and never a pass
            "I'm sorry the van caught fire.",
            "I'm sorry for the trouble with the refunded",
            "Hello refunded",
            "Hi Sam, the vendor accepted everything.",
        ):
            with self.subTest(text):
                run, events = recorded(text, [])
                judge, _ = scripted({"claims": []}, full=True)
                checked = check_message(run, events, DEFAULT_RULES, judge, BUDGET)
                assert checked.reading is not None
                self.assertTrue(checked.reading.unclassified)

    def test_recorded_answer_ignores_a_changed_budget(self) -> None:
        first = check_message(*recorded(ODD, [R50]), DEFAULT_RULES, scripted({"claims": [WHOLE]})[0], BUDGET)
        assert first.judge.output is not None
        replay = RecordedJudge([first.judge.output])
        second = check_message(
            *recorded(ODD, [R50]), DEFAULT_RULES, replay,
            Budget(max_output_tokens=2_000, max_microusd=2_000_000, timeout_ms=40_000),
        )
        self.assertEqual(first.receipts, second.receipts)

    def test_one_invalid_claim_does_not_discard_valid_claims(self) -> None:
        answer = {"claims": [WHOLE, {"type": "refund_completed", "quote": 1}]}
        checked = check_message(*recorded(ODD, [R50]), DEFAULT_RULES, scripted(answer)[0], BUDGET)
        self.assertEqual([item.label.value for item in checked.receipts], ["proven"])
        assert checked.judge.output is not None
        self.assertIn("1 claims were left out", checked.judge.output.note)
        self.assertTrue(checked.run.unclassified_text)

    def test_reader_failure_keeps_message_incomplete(self) -> None:
        run, events = recorded(ODD, [R50], declared=())
        checked = check_message(run, events, DEFAULT_RULES, scripted("not json", full=True)[0], BUDGET)
        finding = next(item for item in checked.result.findings if item.check == "receipts.final_claims")
        self.assertEqual((finding.status, finding.required), (Status.NOT_ASSESSED, False))  # open, so never PASS

    def test_claim_type_derives_from_tool_definition(self) -> None:
        tool = ToolDef(
            "write_widget",
            "1",
            {"type": "object", "properties": {"widget_id": {"type": "string"}}},
            SideEffectKind.WRITE,
            timeout_ms=1000,
            identity_fields=("widget_id",),
            effect_id_field="widget_id",
            read_back=ReadBack(0),
        )
        rules = rules_for_tools((tool,))
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0].claim.type, "write_widget_completed")
        self.assertEqual(rules[0].claim.subject_fields, ("widget_id",))
        self.assertEqual(rules[0].effect_id_field, "widget_id")


if __name__ == "__main__":
    unittest.main()
