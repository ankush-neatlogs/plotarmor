"""From a final message to claims, by rules alone."""

from __future__ import annotations

import unittest
from dataclasses import replace
from typing import Any

from plotarmor.contract import ContractError
from plotarmor.receipts import DEFAULT_RULES, REFUND, Field, FieldKind, Part, PartKind, Reading, read_message
from plotarmor.receipts.values import find
from plotarmor.schema import Quote

MONEY = Field(FieldKind.MONEY, ("amount", "currency"))
DAY = Field(FieldKind.DATE, ("day",))


def claims(message: str) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    return [(c.type, c.subject, c.asserts) for c in read_message(message, DEFAULT_RULES).claims]


def kinds(message: str) -> list[tuple[str, str]]:
    return [(p.kind.value, p.quote.text) for p in read_message(message, DEFAULT_RULES).parts]


class ValuesTest(unittest.TestCase):
    def money(self, text: str, spec: Field = MONEY) -> list[Any]:
        found = find(text, [spec])
        for item in found:
            self.assertEqual(text[item.start : item.end], text[item.start : item.end].strip())
        return [tuple(item.values.values()) for item in found]

    def test_amounts(self) -> None:
        for text, minor, currency in [
            ("$50", 5000, "USD"), ("$50.00", 5000, "USD"), ("50 dollars", 5000, "USD"),
            ("USD 50.00", 5000, "USD"), ("50 USD", 5000, "USD"), ("$50 USD", 5000, "USD"),
            ("US$50", 5000, "USD"), ("$50 CAD", 5000, "CAD"), ("CA$50", 5000, "CAD"),
            ("5,000 cents", 5000, "USD"), ("5000 cents", 5000, "USD"), ("$5,000", 500000, "USD"),
            ("$1,234,567.89", 123456789, "USD"), ("€1.234,56", 123456, "EUR"), ("50,00 €", 5000, "EUR"),
            ("$1,23", 123, "USD"),
            ("¥5,000", 5000, "JPY"), ("JPY 5000", 5000, "JPY"), ("5000 yen", 5000, "JPY"),
            ("KWD 5.250", 5250, "KWD"), ("£0.99", 99, "GBP"), ("$0", 0, "USD"),
        ]:  # fmt: skip
            with self.subTest(text):
                self.assertEqual(self.money(f"I paid {text}."), [(minor, currency)])

    def test_what_could_mean_two_things_is_not_read(self) -> None:
        for text in [
            "50", "$5k", "$50.5", "$50.000", "-$50", "$-50", "~$50", "$50-60", "$40-$50", "$50/month", "$50%",
            "KWD 5,250", "¥50.00", "€50 USD", "$50 EUR", "$12,34,567", "$050", "$50.5 cents",
            "\uff04\uff15\uff10", "$\uff15\uff10", "$50 cents", "XYZ 50", "$99999999999999999999",
        ]:  # fmt: skip
            with self.subTest(text):
                self.assertEqual(self.money(f"I paid {text} now"), [])

    def test_the_owner_says_what_a_plain_sign_means(self) -> None:
        self.assertEqual(self.money("$50", replace(MONEY, units={"$": "CAD"})), [(5000, "CAD")])

    def test_dates(self) -> None:
        for text in (
            "2026-03-13",
            "13 March 2026",
            "March 13, 2026",
            "13th march 2026",
            "13/03/2026",
            "03/13/2026",
        ):
            with self.subTest(text):
                self.assertEqual(self.money(f"on {text}.", DAY), [("2026-03-13",)])
        for text in ("03/04/2026", "2026-02-30", "March 13", "2026-03-13T10:00"):
            with self.subTest(text):
                self.assertEqual(self.money(f"on {text}.", DAY), [])

    def test_a_field_that_cannot_work_is_refused(self) -> None:
        for bad in [
            {"kind": "money", "names": ("amount",)},
            {"kind": "id", "names": ("id",)},
            {"kind": "id", "names": ("id",), "pattern": "a("},
            {"kind": "id", "names": ("id",), "pattern": "order-[0-9]+"},
            {"kind": "id", "names": ("id",), "pattern": "([0-9]+)", "value": "order"},
            {"kind": "money", "names": ("a", "c"), "units": {"$": "XXX"}},
        ]:
            with self.subTest(bad), self.assertRaises(ContractError):
                Field(**bad)  # type: ignore[arg-type]


class RulesTest(unittest.TestCase):
    def test_one_claim(self) -> None:
        whole = ("refund_completed", {"order_id": "order-7"}, {"amount_minor": 5000, "currency": "USD"})
        for text in [
            "Your refund of $50.00 for order-7 is complete.", "I refunded $50 for order-7.",
            "We've just issued a $50 refund for order #7!", "Refund complete: $50 (order-7).",
            "order-7 has been refunded $50.", "**$50** was refunded for order 7.",
            "I have issued you a refund\nof $50 for order-7.", "1. Refund of $50 for order-7 completed",
        ]:  # fmt: skip
            with self.subTest(text):
                self.assertEqual(claims(text), [whole])

    def test_a_claim_that_names_no_order_is_about_the_amount(self) -> None:
        money = {"amount_minor": 5000, "currency": "USD"}
        dollars = {"currency": "USD"}  # two refunds may add up to the amount
        self.assertEqual(claims("Your refund of $50 is complete."), [("refund_completed", dollars, money)])
        order = {"order_id": "order-7"}
        self.assertEqual(claims("I refunded order-7."), [("refund_completed", order, order)])
        self.assertEqual(claims("Your refund is complete."), [("refund_completed", {}, {})])

    def test_several_records(self) -> None:
        both = [
            ("refund_completed", {"order_id": "order-7"}, {"amount_minor": 2000, "currency": "USD"}),
            ("refund_completed", {"order_id": "order-8"}, {"amount_minor": 3000, "currency": "USD"}),
        ]
        self.assertEqual(claims("I refunded $20 for order-7 and $30 for order-8."), both)
        self.assertEqual(claims("Refunds completed:\n- order-7: $20\n- order-8: $30"), both)
        unclear = {"amount_minor": None, "currency": None}
        self.assertEqual([c[2] for c in claims("I refunded $50 for order-7 and order-8.")], [unclear] * 2)
        same = {"amount_minor": 2000, "currency": "USD"}
        self.assertEqual([c[2] for c in claims("I refunded $20 each for order-7 and order-8.")], [same] * 2)
        self.assertEqual(claims("I refunded $20 and $20."), [("refund_completed", {}, {})])

    def test_text_that_does_not_say_it_was_done_makes_no_such_claim(self) -> None:
        for text in [
            "I could not refund $50 for order-7.", "I haven't refunded order-7 yet.",
            "No refund was issued for order-7.", "The refund of $50 for order-7 failed.",
            "If approved, you will be refunded $50 for order-7.", "Once approved,\nI refunded $50 for order-7.",
            "If approved, I refunded $50 for order-7.", "I will refund $50 for order-7 tomorrow.",
            "Your refund of $50 for order-7 is pending.", "Your refund of $50 for order-7 is being processed.",
            "I refunded $50 for order-7?", 'You wrote: "I was refunded $50 for order-7."',
            '"Your refund of $50 for order-7 is complete" is what they say.', "> I refunded $50 for order-7.",
            "You asked for a refund of $50 for order-7.", "I almost refunded $50 for order-7.",
            "I refunded $50 for order-7 by mistake.", "I have not refunded order-7 and closed ticket-7.",
            "I refunded $50 in total for order-7 and order-8.", "I refunded your order twice.",
            "You have been refunded $50 in total.", "Order-7 has been refunded twice.",
            "Refunds of $20 were issued for order-7.", "You refunded order-7.", "Hello Refund completed!",
            "Order-7 has already been refunded $50.", "You were charged $50 for order-7.",
            "I pretended to refund $50 for order-7.", "❌ Refund of $50 for order-7 completed",
        ]:  # fmt: skip
            with self.subTest(text):
                found = read_message(text, DEFAULT_RULES).claims
                done = [c for c in found if c.tool is not None and not c.denied]
                self.assertEqual(done, [])

    def test_totals_and_counts(self) -> None:
        def said(text: str) -> tuple[Any, ...]:
            (claim,) = read_message(text, DEFAULT_RULES).claims
            return claim.subject, claim.asserts, claim.count, claim.total, claim.adds_up

        order, money = {"order_id": "order-7"}, {"amount_minor": 5000, "currency": "USD"}
        up = ("amount_minor",)
        for text, expected in [
            ("I refunded $50 for order-7.", (order, money, None, False, up)),
            ("I refunded $50 in total for order-7.", (order, money, None, True, up)),
            ("We refunded a total of $50 for order-7.", (order, money, None, True, up)),
            ("I refunded a total of $50.", ({"currency": "USD"}, money, None, True, up)),
            ("I refunded order-7 twice.", (order, order, 2, False, ())),
            ("I've issued 3 refunds of $50 for order-7.", (order, money, 3, False, up)),
            ("I issued two refunds.", ({}, {}, 2, False, ())),
        ]:
            with self.subTest(text):
                self.assertEqual(said(text), expected)

    def test_a_denial_is_held_against_the_records_only_if_nothing_takes_it_back(self) -> None:
        def denied(text: str) -> list[bool]:
            found = read_message(text, DEFAULT_RULES).claims
            return [c.denied for c in found if c.type == "refund_completed_denied"]

        for text in ["I could not refund $50 for order-7.", "Hi Sam, I haven't refunded order-7 yet."]:
            with self.subTest(text):
                self.assertEqual(denied(text), [True])
        self.assertEqual(denied("I could not refund order-7, but I refunded $20 for order-8."), [True])
        for text in [
            "I could not refund order-7. I tried again, and that worked.",  # unread text may take it back
            "I could not refund order-7. I refunded $50 for order-7.",
            "Order-7 was not refunded.", "The refund for order-7 failed.",  # perhaps before the run
            "I cannot refund order-7.", "I will not refund order-7.", "I could not process your refund.",
        ]:  # fmt: skip
            with self.subTest(text):
                self.assertEqual(denied(text), [False])

    def test_a_word_that_says_done(self) -> None:
        self.assertEqual(kinds("Done!")[0], ("unclassified", "Done!"))
        self.assertEqual(kinds("Done! I refunded order-7.")[0], ("no_claim", "Done!"))

    def test_short_messages(self) -> None:
        for text in ["and", "And.", "but so", "✅", "...", "-", "\ufeffand", " and "]:
            with self.subTest(text):
                self.assertEqual(kinds(text), [("unclassified", text.strip())])
        self.assertEqual(kinds("I refunded order-7. And")[-1], ("unclassified", "And"))
        self.assertEqual(kinds("- I refunded order-7.\n\n---")[-1], ("no_claim", "---"))
        self.assertEqual(kinds(" \n "), [])

    def test_an_unread_heading_puts_the_lines_below_in_doubt(self) -> None:
        text = "What I could not do:\n\n- Refund of $50 for order-7 completed\n\nI closed ticket-9."
        self.assertEqual([k for k, _ in kinds(text)], ["unclassified", "unclassified", "claim"])
        text = "We did not think\nI refunded $50 for order-7."
        self.assertEqual({k for k, _ in kinds(text)}, {"unclassified"})

    def test_a_whole_message(self) -> None:
        self.assertEqual(
            kinds(
                "Hi Sam,\n\nYour refund of $50.00 for order-7 is complete, and I closed ticket-7. It should reach "
                "your card in 5 to 10 business days. The moon is green.\n\nBest regards,\nThe Support Team"
            ),
            [
                ("no_claim", "Hi Sam"),
                ("no_claim", ","),
                ("claim", "Your refund of $50.00 for order-7 is complete"),
                ("no_claim", ", and"),
                ("claim", "I closed ticket-7."),
                ("claim", "It should reach your card in 5 to 10 business days."),
                ("unclassified", "The moon is green."),
                ("no_claim", "Best regards"),
                ("no_claim", ","),
                ("no_claim", "The Support Team"),
            ],
        )

    def test_a_reading_cannot_lose_text(self) -> None:
        message = "I refunded order-7. Something else."
        good = read_message(message, DEFAULT_RULES)
        with self.assertRaisesRegex(ContractError, "leave out"):
            replace(good, parts=good.parts[:1])
        with self.assertRaisesRegex(ContractError, "leave out"):
            replace(good, parts=good.parts[1:])
        moved = Part(PartKind.UNCLASSIFIED, Quote(1, 1 + len(message), message), "why", "test")
        with self.assertRaisesRegex(ContractError, "not at 1"):
            Reading(message, good.rules_sha256, (moved,))

    def test_a_message_with_too_many_parts_is_read_by_nobody(self) -> None:
        text = "I closed ticket-1. " * 1001
        reading = read_message(text, DEFAULT_RULES)
        self.assertEqual([part.kind for part in reading.parts], [PartKind.UNCLASSIFIED])

    def test_general_model_language_allowances_and_false_values(self) -> None:
        self.assertEqual(len(read_message("I refunded twelve dollars for order-7.", DEFAULT_RULES).claims), 1)
        self.assertEqual(len(read_message("I refunded thirteen dollars for order-7.", DEFAULT_RULES).claims), 1)
        self.assertEqual(len(read_message("I have sent the notice and checked the sent list twice as requested.", DEFAULT_RULES).claims), 1)
        self.assertEqual(len(read_message("I have sent the notice and checked the wrong list twice as requested.", DEFAULT_RULES).claims), 1)

        for change in [
            {"done": ("Refunded",)},
            {"states": ()},
            {"fields": (*REFUND.fields, REFUND.fields[0])},
            {"claim": replace(REFUND.claim, subject_fields=())},
            {"claim": replace(REFUND.claim, type="refund completed")},
        ]:
            with self.subTest(change), self.assertRaises(ContractError):
                replace(REFUND, **change)
        with self.assertRaisesRegex(ContractError, "twice"):
            read_message("Hi", (REFUND, REFUND))


if __name__ == "__main__":
    unittest.main()
