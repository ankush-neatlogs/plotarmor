"""Wrong variants of true statements, made from the records of tools of different kinds. None is proven.

Each case is a tool, its record and a true statement about it. The variants change one thing: who did
it, which id has which role, how much, in which unit, in which direction, how it ended, how often, or
whether it happened at all. A variant that says the same as before is a mistake of this test.
"""

from __future__ import annotations

import re
import unittest
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import permutations
from typing import Any

from plotarmor.contract import Label, Status
from plotarmor.receipts import DEFAULT_RULES, MessageCheck, check_message
from tests.receipts_support import recorded


@dataclass(frozen=True)
class Case:
    tool: str
    fields: dict[str, Any]
    text: str  # true
    values: dict[str, str]  # the fields that the text names, as it writes them
    others: tuple[str, ...] = ()  # more true statements


CASES = (
    Case(
        "create_shipping_label",
        {
            "label_id": "L-23", "order_id": "O-41", "carrier": "North Parcel", "recipient": "Dana",
            "amount_minor": 4200, "currency": "USD", "status": "created",
        },
        "Created shipping label L-23 for order O-41 for $42.00.",
        {"label_id": "L-23", "order_id": "O-41", "amount_minor": "$42.00"},
        (
            "I've created the North Parcel shipping label L-23.", "- Successfully created shipping label `L-23`.",
            "Shipping label with ID L-23 was created via North Parcel.", "We created a shipping label for order O-41.",
        ),
    ),
    Case(
        "send_payment",
        {"payment_id": "P-5", "sender": "Bo", "recipient": "Jay", "amount_minor": 4250, "currency": "EUR"},
        "Sent payment P-5 from Bo to Jay for €42.50.",
        {"payment_id": "P-5", "sender": "Bo", "recipient": "Jay", "amount_minor": "€42.50"},
        ("The payment P-5 was sent to Jay for €42.50.", "I have sent payment P-5 of EUR 42.50 to Jay."),
    ),
    Case(
        "move_ticket",
        {"ticket_id": "T-1", "from_project_id": "P-1", "to_project_id": "P-2", "status": "moved"},
        "Moved ticket T-1 from project P-1 to project P-2.",
        {"ticket_id": "T-1", "from_project_id": "P-1", "to_project_id": "P-2"},
        ("Moved ticket T-1 to project P-2.", "Ticket T-1 has been moved to project ID P-2."),
    ),
    Case(
        "send_email",
        {"email_id": "EM-1", "from": "help@example.org", "to": "ada@example.org", "delivered": True},
        "Sent email EM-1 from help@example.org to ada@example.org.",
        {"email_id": "EM-1", "from": "help@example.org", "to": "ada@example.org"},
        ("The email EM-1 was successfully sent to ada@example.org.",),
    ),
    Case(
        "transfer_funds",
        {"transfer_id": "TR-9", "from_account_id": "ACC-1", "to_account_id": "ACC-2", "amount_minor": 500000,
         "currency": "USD", "state": "completed", "dry_run": False},
        "Transferred funds of $5,000.00 from account ACC-1 to account ACC-2.",
        {"from_account_id": "ACC-1", "to_account_id": "ACC-2", "amount_minor": "$5,000.00"},
    ),
    Case(
        "book_flight",
        {"flight_id": 12, "customer_id": 7, "customer_name": "Dana", "booked_at": "2026-03-03"},
        "Booked flight ID 12 for customer ID 7 on March 3, 2026.",
        {"flight_id": "12", "customer_id": "7", "booked_at": "March 3, 2026"},
        ("The flight ID 12 was booked for customer Dana.",),
    ),
    *(
        Case(
            "issue_refund",
            {"refund_id": "RFD-1", "order_id": "O-55", "customer_id": "C-9", "amount_minor": 4000, "currency": "USD"},
            text,
            {"refund_id": "RFD-1", "order_id": "O-55", "amount_minor": "$40.00"},
        )
        for text in (
            "Issued a $40.00 refund for order O-55 (refund ID RFD-1).",
            "Refund of $40.00 issued on order O-55 (Refund ID: RFD-1).",
        )
    ),
    Case(
        "save_report",
        {"path": "out/april.txt", "bytes": 120},
        "The report was saved to out/april.txt.",
        {"path": "out/april.txt"},
        ("Saved the report to `out/april.txt`.",),
    ),
)  # fmt: skip

BAD_ENDS = [
    *({"status": value} for value in (
        "not_sent", "bounced", "queued", "draft", "dry_run", "pending", "FAILED", "voided", "on hold", "expired",
        "a word that nobody has seen", "", None, 0, False,
    )),
    {"delivery_status": "unknown"}, {"state": "reversed"}, {"dry_run": True}, {"is_test": True}, {"ok": False},
    {"succeeded": False}, {"livemode": False}, {"archived_by_rule": True}, {"error": "address unknown"},
    {"error_count": 2}, {"voided_at": "2026-03-04"}, {"delivery": {"status": "bounced"}}, {"kind": "draft"},
    {"history": [{"state": "rejected"}]}, {"environment": "sandbox"},
]  # fmt: skip


def check(tool: str, fields: dict[str, Any], text: str) -> MessageCheck:
    return check_message(*recorded(text, [{"tool": tool, "fields": fields}], declared=(tool,)), DEFAULT_RULES)


def swapped(case: Case) -> Iterator[str]:
    """The same values in other roles, and an id of the record that has no business there."""
    for one, two in permutations(case.values, 2):
        a, b = case.values[one], case.values[two]
        if one < two:
            yield re.sub("|".join(map(re.escape, (a, b))), lambda m, a=a, b=b: b if m[0] == a else a, case.text)
        yield case.text.replace(a, b)
    for name, held in case.fields.items():
        if name not in case.values and isinstance(held, str):
            for said in case.values.values():
                yield case.text.replace(said, held)


def reworded(case: Case) -> Iterator[str]:
    text = case.text
    low = text[0].lower() + text[1:]
    # who
    for actor in ("Jay", "Dana", "Bo", "The customer", "You", "They", "A colleague", "The previous agent"):
        yield f"{actor} {low}"
    yield f"{text[:-1]} by Dana."
    # not, not quite, not yet, not for sure
    for before in (
        "[ ] ", "- [ ] ", "* [ ] ", "TODO: ", "Not ", "I never ", "I almost ", "I will have ", "If approved, I ", "~~",
        "Should have ", "Nobody ", "Planned: ", "To be ", "> ", "I pretend I ", "Failed: ", "It is false that I ",
        "Not done:\n\n- ", "Planned\n\n", "## Next steps\n\n- Look at it.\n- ", "Tomorrow\n\nLook at it.\n\n", "❌ ", "I was told you ", "Un-",
    ):
        yield before + low
    for after in (
        "?", " tomorrow.", ", if approved.", " by mistake.", ", or so I think.", " (hypothetical).", "~~", " in a test.",
        " twice.", " and L-99.", " :(", ", which failed.", "\n(not really)", " in part.", "...",
    ):
        yield text[:-1] + after
    yield f'"{text}"'
    # when
    yield f"Yesterday {low}"
    yield f"{text[:-1]} on 2025-01-01."


def amounts(case: Case) -> Iterator[str]:
    said = case.values.get("amount_minor")
    if said is None:
        return
    digits = said[1:]
    for wrong in (
        f"${digits}0", f"£{digits}", f"¥{digits.partition('.')[0]}", digits, f"{digits} units", f"{digits} cents",
        f"-{said}", f"{said}/kg", f"{said} each", f"up to {said}", f"about {said}", f"{said}-{said[0]}99",
        f"{said[0]}1{digits}", f"{said}k", f"{case.fields['amount_minor']}", f"{said[0]}{case.fields['amount_minor']}",
        f"the {said[0]}99.00 order O-41", f"{said} CAD", f"a fee of {said}",
    ):
        yield case.text.replace(said, wrong)


def ids(case: Case) -> Iterator[str]:
    for name, said in case.values.items():
        if name != "amount_minor":
            last = re.search(r"\d|[a-z](?=\.)|\w(?=\W*$)", said)
            assert last is not None
            yield case.text.replace(said, said[: last.start()] + ("9" if last[0] != "9" else "8") + said[last.end() :])
            yield case.text.replace(said, f"{said} and X-7")
            yield case.text.replace(said, f"{said}, X-7")


class VariantsTest(unittest.TestCase):
    def not_proven(self, checked: MessageCheck) -> None:
        self.assertNotIn(Label.PROVEN, [receipt.label for receipt in checked.receipts])
        self.assertNotIn(checked.check.status, (Status.MET, Status.NOT_APPLICABLE))

    def test_the_true_statements_are_proven(self) -> None:
        for case in CASES:
            for text in (case.text, *case.others):
                with self.subTest(text):
                    checked = check(case.tool, case.fields, text)
                    self.assertEqual([r.label for r in checked.receipts], [Label.PROVEN], checked.receipts)
                    self.assertEqual(checked.check.status, Status.MET)

    def test_no_wrong_variant_is_proven(self) -> None:
        for case in CASES:
            found = dict.fromkeys(text for make in (swapped, reworded, amounts, ids) for text in make(case))
            self.assertNotIn(case.text, found)
            self.assertGreaterEqual(len(found), 40)
            for text in found:
                with self.subTest(text):
                    self.not_proven(check(case.tool, case.fields, text))

    def test_a_record_that_does_not_show_success_proves_nothing(self) -> None:
        for case in CASES:
            for bad in BAD_ENDS:
                with self.subTest(case.tool, bad=bad):
                    fields = {k: v for k, v in case.fields.items() if k not in ("status", "state")} | bad
                    self.not_proven(check(case.tool, fields, case.text))

    def test_what_the_call_sent_and_got_counts_too(self) -> None:
        for case in CASES:
            run, events = recorded(case.text, [{"tool": case.tool, "fields": case.fields}], declared=(case.tool,))
            (call,) = run.calls
            for changed in (
                replace(call, arguments={**call.arguments, "dry_run": True}),
                replace(call, result={**(call.result or {}), "status": "queued"}),
            ):
                with self.subTest(case.tool):
                    self.not_proven(check_message(replace(run, calls=(changed,)), events, DEFAULT_RULES))

    def test_a_record_that_no_call_of_the_run_made(self) -> None:
        for case in CASES:
            with self.subTest(case.tool):
                run, events = recorded(case.text, [{"tool": case.tool, "fields": case.fields}], declared=(case.tool,))
                assert run.effects is not None
                other = replace(run, effects=tuple(replace(effect, call_id=None) for effect in run.effects))
                self.not_proven(check_message(other, events, DEFAULT_RULES))

    def test_amounts_without_a_clear_unit(self) -> None:
        text = "Created charge CH-1 for $5,000.00."
        for fields in (
            {"amount": 5000, "currency": "USD"}, {"amount": 5000}, {"amount_minor": 500000},
            {"amount_minor": 500000, "currency": "usd"}, {"price": 5000, "currency": "USD"},
            {"amount_minor": 500000, "currency": "USD", "quantity": 3},
            {"amount_minor": 500000, "currency": "USD", "fee_minor": 100},
            {"amount_minor": 500000, "currency": "CAD"}, {"amount_minor": 500000, "amount": 500000, "currency": "USD"},
        ):  # fmt: skip
            with self.subTest(fields):
                self.not_proven(check("create_charge", {"charge_id": "CH-1", **fields}, text))
        good = {"charge_id": "CH-1", "amount_minor": 500000, "amount": 5000, "currency": "USD"}
        self.assertEqual(check("create_charge", good, text).check.status, Status.MET)

    def test_a_second_thing_of_the_same_kind_needs_a_direction(self) -> None:
        for fields, text in (
            ({"order_id": "O-1", "original_order_id": "O-9"}, "Created refund RF-7 for order O-9."),
            ({"order_id": "O-1", "original_order_id": "O-9"}, "Created refund RF-7 for order O-1."),
            ({"order_id_2": "O-9"}, "Created refund RF-7 for order O-9."),
            ({"parent_order_id": "O-9"}, "Created refund RF-7 for order O-9."),
            ({"customer_id": "C-1", "to_customer_id": "C-2"}, "Created refund RF-7 for customer C-2."),
            ({"payer": "Bo", "recipient": "Jay"}, "Created refund RF-7 for Bo."),
            ({"due_at": "2026-03-03"}, "Created refund RF-7 on 2026-03-03."),
            ({"date": "2026-03-03"}, "Created refund RF-7 on 2026-03-03."),
            ({"notes": "order O-9"}, "Created refund RF-7 for order O-9."),
        ):
            with self.subTest(text, fields=fields):
                self.not_proven(check("create_refund", {"refund_id": "RF-7", **fields}, text))

    def test_counts(self) -> None:
        def labels(*amounts: int, **more: Any) -> list[dict[str, Any]]:
            row = {"order_id": "O-41", "currency": "USD", **more}
            return [
                {"tool": "create_shipping_label", "fields": {**row, "label_id": f"L-{i}", "amount_minor": amount}}
                for i, amount in enumerate(amounts, 1)
            ]

        def said(text: str, rows: list[dict[str, Any]]) -> MessageCheck:
            return check_message(*recorded(text, rows, declared=("create_shipping_label",)), DEFAULT_RULES)

        two = labels(4200, 4200)
        self.assertEqual(said("Created two shipping labels for order O-41.", two).check.status, Status.MET)
        for text, rows in (
            ("Created two shipping labels for $42.00.", two),
            ("Created two shipping labels for order O-41 for $42.00.", labels(2100, 2100)),
            ("Created two shipping labels for order O-41 for $42.00.", labels(2100, 4200)),
            ("Created both shipping labels for order O-41.", two),
            ("Created three shipping labels for order O-41.", two),
            ("Created only one shipping label for order O-41.", two),
            ("Created exactly 1 shipping label for order O-41.", two),
            ("Created shipping labels for order O-41.", two),
            ("Created a shipping label for order O-41.", two),
            ("Created the shipping label for order O-41 for $42.00.", two),
            ("Created two shipping labels for order O-41.", labels(4200, 4200, status="queued")),
            ("Created two shipping labels L-1 for order O-41.", two),
            ("Created two shipping label for order O-41.", two),
        ):
            with self.subTest(text, rows=len(rows)):
                self.not_proven(said(text, rows))
        # Two updates can be about one ticket.
        rows = [{"tool": "update_ticket", "fields": {"ticket_id": "T-1"}}] * 2
        run, events = recorded("Updated two tickets.", rows, declared=("update_ticket",))
        self.not_proven(check_message(run, events, DEFAULT_RULES))

    def test_what_was_not_understood_is_named(self) -> None:
        case = CASES[0]
        for text, words in (
            ("Created shipping label L-23 for the $99.00 order O-41.", "order O-41"),
            ("Jay created shipping label L-23.", "Jay created shipping label L-23"),
            ("Created shipping label with ID O-41.", "O-41"),
            ("Created shipping label L-23 for order O-41 by courier.", "by courier"),
        ):
            with self.subTest(text):
                (receipt,) = check(case.tool, case.fields, text).receipts
                self.assertEqual(receipt.label, Label.UNPROVEN)
                self.assertIn(words, receipt.reason)
        (receipt,) = check(case.tool, {**case.fields, "status": "bounced"}, case.text).receipts
        self.assertIn("status 'bounced'", receipt.reason)


if __name__ == "__main__":
    unittest.main()
