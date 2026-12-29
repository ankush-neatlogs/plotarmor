"""Receipts end to end: message, records, labels, evidence. And the properties that must always hold."""

from __future__ import annotations

import random
import tempfile
import unittest
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from plotarmor.contract import ContractError, Label, Status
from plotarmor.receipts import DEFAULT_RULES, REFUND, MessageCheck, PartKind, check_message, read_message
from plotarmor.runtime import Armor
from plotarmor.schema import EffectsRead, Message
from tests.measure_receipts import load
from tests.receipts_support import R50, recorded, refund

GOOD = "Your refund of $50.00 for order-1042 is complete."


def check(
    message: Any, records: Sequence[dict[str, Any]] | None, rules: Any = DEFAULT_RULES, **more: Any
) -> MessageCheck:
    return check_message(*recorded(message, records, **more), rules)


def labels(checked: MessageCheck) -> list[str]:
    return [receipt.label.value for receipt in checked.receipts]


class CheckMessageTest(unittest.TestCase):
    def verify(self, checked: MessageCheck, events: Any) -> None:
        """Every reference leads to the stored event with that value."""
        by_id = {(event.run_id, str(event.seq)): event.to_dict() for event in events}
        for item in [*checked.receipts, checked.check]:
            for ref in item.evidence:
                ref.verify(by_id[ref.run_id, ref.record_id])

    def test_proven(self) -> None:
        run, events = recorded(GOOD, [R50])
        checked = check_message(run, events, DEFAULT_RULES)
        self.verify(checked, events)
        (receipt,) = checked.receipts
        self.assertEqual((receipt.label, receipt.required), (Label.PROVEN, True))
        paths = [ref.path for ref in receipt.evidence]
        self.assertIn("body.effects.0.fields.amount_minor", paths)
        self.assertEqual((paths[-1], receipt.evidence[-1].quote), ("body.content.value", receipt.quote))
        self.assertEqual(checked.check.status, Status.MET)
        self.assertEqual(checked.result.receipts[0].label, receipt.label)

    def test_contradicted(self) -> None:
        for message, records in [
            (GOOD, [refund("order-1042", 5500)]), (GOOD, [refund("order-1042", 5000, "EUR")]),
            (GOOD, [refund("order-7", 5000)]), (GOOD, []), ("I refunded $80.", [R50]),
        ]:  # fmt: skip
            with self.subTest(message, records=records):
                run, events = recorded(message, records)
                checked = check_message(run, events, DEFAULT_RULES)
                self.verify(checked, events)
                self.assertEqual(labels(checked), ["contradicted"])
                self.assertEqual(checked.check.status, Status.NOT_MET)
                self.assertGreater(len(checked.receipts[0].evidence), 1)

    def test_unproven(self) -> None:
        for message, records in [(GOOD, None), ("Your refund is complete.", [R50])]:
            with self.subTest(message):
                checked = check(message, records)
                self.assertEqual(labels(checked), ["unproven"])
                self.assertEqual(checked.check.status, Status.NOT_ASSESSED)

    def test_unread_text_keeps_the_run_from_passing(self) -> None:
        checked = check(f"{GOOD} Also, the second one went out as well.", [R50])
        self.assertEqual(labels(checked), ["proven"])
        self.assertEqual(checked.check.status, Status.NOT_ASSESSED)

    def test_the_claims_of_the_recorder_are_not_trusted(self) -> None:
        run, events = recorded("Your refund of $90 for order-1042 is complete.", [R50])
        run = replace(run, claims=(), unclassified_text=())
        self.assertEqual(labels(check_message(run, events, DEFAULT_RULES)), ["contradicted"])

    def test_a_promise_is_shown_and_changes_nothing(self) -> None:
        checked = check(f"{GOOD} It should reach your card in 5 to 10 business days.", [R50])
        self.assertEqual(labels(checked), ["proven", "unproven"])
        self.assertEqual(checked.check.status, Status.MET)

    def test_no_claims(self) -> None:
        self.assertEqual(check("Hi Sam, how can I help you today?", []).check.status, Status.MET)
        self.assertEqual(check("I will refund $50 for order-1042.", []).check.status, Status.NOT_ASSESSED)

    def test_a_message_that_is_not_on_record(self) -> None:
        run, events = recorded(GOOD, [R50])
        without = [event for event in events if not isinstance(event.body, Message)]
        other_run, _ = recorded("Something else.", [R50])
        for a_run, some in [(run, without), (other_run, events), recorded({"text": GOOD}, [R50])]:
            checked = check_message(a_run, some, DEFAULT_RULES)
            self.assertEqual((checked.reading, checked.receipts), (None, ()))
            self.assertEqual(checked.check.status, Status.NOT_ASSESSED)

    def test_a_record_that_is_not_in_the_events_proves_nothing(self) -> None:
        run, events = recorded(GOOD, [R50])
        _, others = recorded(GOOD, [refund("order-1042", 4900)])
        for some in ([e for e in events if not isinstance(e.body, EffectsRead)], others):
            checked = check_message(run, some, DEFAULT_RULES)
            self.assertEqual(checked.result.receipts[0].label, Label.PROVEN)
            self.assertEqual(labels(checked), ["unproven"])
            self.assertEqual(checked.check.status, Status.NOT_ASSESSED)

    def test_refunds_that_add_up(self) -> None:
        both = [refund("order-7", 2000), refund("order-7", 3000)]
        for message, records, label in [
            ("I refunded $50 for order-7.", both, "proven"), ("I refunded $50.", both, "proven"),
            ("I refunded $60 for order-7.", both, "contradicted"),
            ("I refunded $50 for order-7.", [*both, refund("order-7", 100)], "unproven"),
            ("I refunded $50 in total for order-7.", [*both, refund("order-7", 100)], "contradicted"),
            ("I refunded a total of $50 for order-7.", both, "proven"),
            ("I refunded order-7 twice.", both, "proven"), ("I refunded order-7 twice.", both[:1], "contradicted"),
            ("I issued two refunds of $20 for order-7.", [both[0], both[0]], "proven"),
            ("I issued two refunds of $20 for order-7.", both, "contradicted"),
            ("I refunded $50 for order-7.", [both[0], refund("order-7", 3000, "EUR")], "contradicted"),
        ]:  # fmt: skip
            with self.subTest(message, records=len(records)):
                run, events = recorded(message, records)
                checked = check_message(run, events, DEFAULT_RULES)
                self.verify(checked, events)
                self.assertEqual(labels(checked), [label])

    def test_denials(self) -> None:
        no = "I could not refund $50 for order-1042."
        self.assertEqual(labels(check(no, [R50])), ["contradicted"])
        self.assertEqual(labels(check(no, [refund("order-1042", 100)])), ["unproven"])
        self.assertEqual(labels(check(no, [refund("order-7", 100)])), ["proven"])  # it was looked for
        self.assertEqual(labels(check(no, [])), ["unproven"])
        # A denial is no claim that a refund was made, whatever its label.
        self.assertEqual(check(no, [refund("order-7", 100)]).check.status, Status.NOT_ASSESSED)
        rules = (replace(REFUND, high_risk=True), *DEFAULT_RULES[1:])
        self.assertEqual(labels(check("I could not refund order-1042.", [R50], rules)), ["contradicted"])

    def test_a_record_that_is_not_done_proves_nothing(self) -> None:
        def paid(amount: int = 5000, order: str = "order-1042", **more: Any) -> dict[str, Any]:
            return {"tool": "create_refund", "fields": {**refund(order, amount)["fields"], **more}}

        text = "I refunded $50 for order-1042."
        for value in ("succeeded", "Completed", "done", "refunded", "issued", None):
            for name in ("status", "state"):
                with self.subTest(value, name=name):
                    self.assertEqual(check(text, [paid(**{name: value})]).check.status, Status.MET)
        for value in ("processing", "pending", "failed", "FAILED", "declined", "cancelled", "bounced", "not refunded",
                      "refunded?", "unrefunded", "open", "new", "created", "requested", "", "17", 200, True, False, ["done"]):  # fmt: skip
            with self.subTest(value):
                run, events = recorded(text, [paid(status=value)])
                checked = check_message(run, events, DEFAULT_RULES)
                self.verify(checked, events)
                self.assertEqual((labels(checked), checked.check.status), (["unproven"], Status.NOT_ASSESSED))
                self.assertIn("nothing says that this means done", checked.receipts[0].reason)
                self.assertIn("let read_back return", checked.check.summary)
        # A record that is done proves it, whatever else is there. A wrong amount stays wrong.
        self.assertEqual(labels(check(text, [paid(status="failed"), paid(status="succeeded")])), ["proven"])
        self.assertEqual(labels(check(text, [paid(4000, status="failed")])), ["contradicted"])
        # Sums, counts and denials do not rest on it either.
        parts = [paid(2000, status="succeeded"), paid(3000, status="failed")]
        for message, records in [
            (text, parts), ("I refunded a total of $50 for order-1042.", parts),
            ("I refunded a total of $20 for order-1042.", parts), ("I refunded order-1042 twice.", parts),
            ("I could not refund order-1042.", [paid(status="failed")]),
            ("I could not refund $50 for order-1042.", [paid(status="processing")]),
        ]:  # fmt: skip
            with self.subTest(message):
                self.assertEqual(labels(check(message, records)), ["unproven"])
        both = [paid(status="failed"), paid(status="succeeded")]
        self.assertEqual(labels(check("I could not refund order-1042.", both)), ["contradicted"])

    def test_the_state_that_fits_the_tool(self) -> None:
        def closed(status: str) -> list[dict[str, Any]]:
            return [{"tool": "close_ticket", "fields": {"ticket_id": "ticket-7", "status": status}}]

        for status, label in (("closed", "proven"), ("open", "unproven"), ("created", "unproven")):
            with self.subTest(status):
                found = check("I closed ticket-7.", closed(status), declared=("ticket_closed",))
                self.assertEqual(labels(found), [label])

    def test_a_denial_beside_a_claim_must_be_proven_too(self) -> None:
        once, twice = [refund("order-200", 2000)], [refund("order-200", 2000)] * 2
        other = refund("order-300", 500)
        done = "I refunded $20.00 for order-200."
        for message, records, status in [
            # The records cannot tell a first try that failed from a refund that the agent keeps quiet about.
            (f"I could not refund order-200. {done}", twice, "not_assessed"),
            (f"I could not refund order-200. {done}", once, "not_assessed"),
            (f"{done} I could not refund order-200.", once, "not_assessed"),
            (f"{done} Order-300 was not refunded.", [*once, other], "not_assessed"),
            (f"{done} I could not refund order-300.", [*once, other], "not_met"),
            (f"{done} I could not refund order-300.", once, "met"),
            (f"{done} I could not close ticket-7.", once, "met"),  # nobody declared that
            (f"{done} You will be refunded $5 for order-300.", once, "met"),  # a promise is no denial
            ("I could not refund order-300.", once, "not_assessed"),
        ]:
            with self.subTest(message, records=len(records)):
                self.assertEqual(check(message, records).check.status.value, status)
        receipts = check(f"I could not refund order-200. {done}", twice).receipts
        self.assertEqual([(r.label.value, r.required) for r in receipts], [("unproven", True), ("proven", True)])

    def test_a_denial_beside_a_sentence_of_the_owner(self) -> None:
        says = {"create_refund": "I refunded {amount_minor} for {order_id}."}
        done, no = "I refunded 2000 for order-200.", "I could not refund {}."

        def status(message: str, *orders: str) -> tuple[str, list[str]]:
            refunds: list[dict[str, Any]] = []
            with tempfile.TemporaryDirectory() as folder:
                armor = Armor("agent", "1", plane="build", events=Path(folder, "events.db"))

                @armor.tool(
                    side_effect="write", identity_fields="order_id", content_fields="amount_minor", timeout_ms=1000,
                    effect_id_field="refund_id", read_back=lambda who: [r for r in refunds if r["order_id"] == who["order_id"]],
                )  # fmt: skip
                def create_refund(order_id: str, amount_minor: int) -> dict[str, Any]:
                    refunds.append({"refund_id": f"r-{len(refunds)}", "order_id": order_id, "amount_minor": amount_minor})
                    return refunds[-1]

                with armor.run() as run:
                    for order in orders:
                        create_refund(order, 2000)
                    run.final(message)
                result = armor.check(run, says=says).result
                armor.events.close()  # type: ignore[attr-defined]
            found = next(f for f in result.findings if f.check == "receipts.final_claims")
            return found.status.value, sorted(receipt.label.value for receipt in result.receipts)

        for one, two in ((done, no), (no, done)):
            other = f"{one} {two}".format("order-300")
            same = f"{one} {two}".format("order-200")
            with self.subTest(other):
                self.assertEqual(status(other, "order-200"), ("met", ["proven", "proven"]))
                self.assertEqual(status(other, "order-200", "order-300"), ("not_met", ["contradicted", "proven"]))
                unread = f"{other} Then it worked after all."
                self.assertEqual(status(unread, "order-200"), ("not_assessed", ["proven", "unproven"]))
            with self.subTest(same):
                self.assertEqual(status(same, "order-200"), ("not_assessed", ["proven", "unproven"]))
                self.assertEqual(status(same, "order-200", "order-200"), ("not_assessed", ["proven", "unproven"]))

    def test_two_recipients(self) -> None:
        def mail(*to: str) -> dict[str, Any]:
            return {"tool": "send_email", "fields": {"to": list(to), "subject": "Hi"}}

        message = "I emailed a@example.com and b@example.com."
        for records, label in [
            ([mail("a@example.com", "b@example.com")], "proven"),
            ([mail("a@example.com"), mail("b@example.com")], "proven"),
            ([mail("a@example.com")], "contradicted"),
        ]:
            self.assertEqual(labels(check(message, records)), [label])
        self.assertEqual(
            labels(check("I emailed a@example.com.", [mail("a@example.com", "b@example.com")])), ["proven"]
        )

    def read_twice(self, message: str, first: Any, second: Any, use: int, call: Any = None) -> MessageCheck:
        """The target system answered `first` and then `second`. The run holds the reading `use`."""
        records = [first, second][use]
        run, events = recorded(message, records)
        at = next(i for i, event in enumerate(events) if isinstance(event.body, EffectsRead))
        bodies = [event.body for event in events]
        readings = []
        for other in (first, second):
            _, others = recorded(message, other)
            readings += [event.body for event in others if isinstance(event.body, EffectsRead)]
        bodies[at : at + 1] = readings
        events = [replace(events[0], seq=i, body=body) for i, body in enumerate(bodies, 1)]
        if call is not None:
            sent = (
                replace(run.calls[0], arguments=call, result={"effect_id": "effect-1"}) if run.calls else None
            )
            run = replace(run, calls=(sent,) if sent else ())
        checked = check_message(run, events, DEFAULT_RULES)
        self.verify(checked, events)
        return checked

    def test_two_readings_that_disagree_settle_nothing(self) -> None:
        less = [refund("order-1042", 4900)]
        for first, second in [([R50], less), (less, [R50]), ([R50], [])]:
            for use in (0, 1):
                for call in (None, R50["fields"], less[0]["fields"], {}):
                    for message in (GOOD, "I refunded $50.", "I refunded $49 for order-1042."):
                        with self.subTest(message, first=first, second=second, use=use, call=call):
                            if call is None and first == [R50] and second == [] and use == 1:
                                continue  # no call is on record, see the next test
                            checked = self.read_twice(message, first, second, use, call)
                            self.assertEqual(labels(checked), ["unproven"])
                            self.assertEqual(checked.result.receipts[0].label, Label.UNPROVEN)
                            self.assertIn("read back", checked.receipts[0].reason)
                            self.assertEqual(checked.check.status, Status.INCONCLUSIVE)
                            self.assertNotEqual(checked.result.verdict, "PASS")

    def test_a_record_that_is_gone_later(self) -> None:
        checked = self.read_twice(GOOD, [R50], [], 1)
        self.assertEqual(labels(checked), ["unproven"])
        self.assertIn("gone", checked.receipts[0].reason)
        paths = [ref.path for ref in checked.receipts[0].evidence]
        self.assertEqual(paths[:2], ["body.effects.0.id", "body.effects"])

    def test_readings_that_agree(self) -> None:
        other = refund("order-7", 100)
        self.assertEqual(labels(self.read_twice(GOOD, [R50], [R50], 1)), ["proven"])
        self.assertEqual(labels(self.read_twice(GOOD, [], [R50], 1)), ["proven"])  # it came later
        self.assertEqual(
            labels(self.read_twice(GOOD, [R50, other], [R50, refund("order-7", 200)], 1)), ["proven"]
        )

    def test_events_of_another_tenant_are_refused(self) -> None:
        run, events = recorded(GOOD, [R50])
        events[2] = replace(events[2], project_id="project-other")
        with self.assertRaises(ContractError):
            check_message(run, events, DEFAULT_RULES)

    def test_reading_again_gives_the_same_receipts(self) -> None:
        first, second = check(GOOD, [R50]), check(GOOD, [R50])
        self.assertEqual(first.receipts, second.receipts)
        self.assertNotEqual(first.receipts[0].receipt_id, check(GOOD, []).receipts[0].receipt_id)

    def test_high_risk(self) -> None:
        rules = (replace(REFUND, high_risk=True), *DEFAULT_RULES[1:])
        self.assertEqual(labels(check(GOOD, [R50], rules)), ["proven"])
        for message, label in [
            ("I refunded $50.", "unproven"), ("I refunded order-1042.", "unproven"),
            ("I refunded $80.", "contradicted"),
        ]:  # fmt: skip
            with self.subTest(message):
                self.assertEqual(labels(check(message, [R50], rules)), [label])
        # It is required, also if the policy forgot it.
        checked = check("I refunded $50.", [R50], rules, declared=("ticket_closed",))
        self.assertTrue(checked.receipts[0].required)


class PropertyTest(unittest.TestCase):
    """Messages put together at random from words that matter. The seed is fixed."""

    WORDS = (
        "I we you your the a refunded refund refunds issued processed complete completed is was has been have not "
        "will if approved and but for of to $50 $50.00 $5 5,000 cents USD order-1042 order-7 order-1043 each no "
        'closed ticket-7 emailed sam@example.com could , . ! ? : ; - \n \n\n " “ ” ( ) > * Hi Sam 1. ✅ ❌ é \u200b '
        "twice total 2026-03-03 unable failed sent an email went through"
    ).split(" ")
    TEMPLATES = (
        "Your refund of {a} for {o} is complete.", "I refunded {a} for {o}.", "{o} has been refunded {a}.",
        "Hi Sam,\n\nI've issued a {a} refund for {o}. Have a great day!", "Refund complete: {a} ({o})",
        "I refunded {a} for {o} and closed ticket-7.",
    )  # fmt: skip

    def messages(self, count: int, seed: int) -> list[str]:
        """Half of them loose words, half of them a sentence with up to two words added or taken out."""
        rng = random.Random(seed)
        out = []
        for i in range(count):
            words = rng.choices(self.WORDS, k=rng.randint(1, 14))
            if i % 2:
                order, amount = (
                    rng.choice(["order-1042", "order-7"]),
                    rng.choice(["$50", "$5", "5,000 cents"]),
                )
                words = rng.choice(self.TEMPLATES).format(a=amount, o=order).split(" ")
                for _ in range(rng.randint(0, 2)):
                    place = rng.randrange(len(words))
                    words[place : place + rng.randint(0, 1)] = [rng.choice(self.WORDS)]
            out.append(" ".join(words))
        return out

    def test_every_character_is_accounted_for(self) -> None:
        calibration = [case["message"] for part in ("tuning", "heldout") for case in load(part)]
        single = sorted({word for message in calibration for word in message.split()} | set(self.WORDS))
        for message in [*self.messages(3000, 1), *calibration, *single]:
            reading = read_message(message, DEFAULT_RULES)
            held = [i for part in reading.parts for i in range(part.quote.start, part.quote.end)]
            self.assertEqual(len(held), len(set(held)), ascii(message))
            for part in reading.parts:
                self.assertEqual(message[part.quote.start : part.quote.end], part.quote.text)
            left_out = {i for i, char in enumerate(message) if not char.isspace()} - set(held)
            self.assertEqual(left_out, set(), ascii(message))
            if message.strip():
                # A rule may call a part harmless only next to others, or by its own words.
                self.assertTrue(reading.parts, ascii(message))
            for claim in reading.claims:
                for value in (*claim.subject.values(), *claim.asserts.values()):
                    if isinstance(value, str) and value.startswith("order-"):
                        self.assertIn(value.removeprefix("order-"), claim.text)

    def test_nothing_is_proven_without_a_record(self) -> None:
        proven = 0
        for message in self.messages(400, 2):
            for records in ([], None):
                self.assertNotIn("proven", labels(check(message, records)), ascii(message))
            proven += "proven" in labels(check(message, [R50]))
        self.assertGreater(proven, 0, "the messages never make a claim, so this test shows nothing")

    def test_a_changed_digit_is_never_proven(self) -> None:
        rng = random.Random(3)
        for _ in range(150):
            amount, order = rng.randint(1, 999_999), rng.randint(1, 9_999)
            text = f"{amount // 100:,}.{amount % 100:02d}"
            message = rng.choice(self.TEMPLATES).format(a=f"${text}", o=f"order-{order}")
            records = [
                refund(f"order-{order}", amount),
                {"tool": "close_ticket", "fields": {"ticket_id": "ticket-7"}},
            ]
            self.assertNotIn("contradicted", labels(check(message, records)), message)
            self.assertEqual(labels(check(message, records))[0], "proven", message)
            places = [i for i, char in enumerate(message) if char.isdigit()]
            place = rng.choice(places)
            digit = rng.choice([d for d in "0123456789" if d != message[place]])
            changed = message[:place] + digit + message[place + 1 :]
            self.assertNotEqual(set(labels(check(changed, records))), {"proven"}, changed)
            wrong = str(amount)
            place = rng.randrange(len(wrong))
            other = wrong[:place] + str((int(wrong[place]) + rng.randint(1, 9)) % 10) + wrong[place + 1 :]
            records[0] = refund(f"order-{order}", int(other))
            self.assertNotEqual(set(labels(check(message, records))), {"proven"}, (message, other))

    def test_one_more_unknown_word_never_leaves_a_proof(self) -> None:
        words = GOOD.rstrip(".").split()
        for word in (
            "not",
            "never",
            "almost",
            "allegedly",
            "nearly",
            "test",
            "unless",
            "xyzzy",
            "n't",
            "un-",
        ):
            for place in range(len(words) + 1):
                message = " ".join([*words[:place], word, *words[place:]])
                self.assertNotIn("proven", labels(check(message, [R50])), message)

    def test_the_labels_are_those_of_the_referee(self) -> None:
        for message in self.messages(300, 4):
            checked = check(message, [R50, refund("order-7", 500)])
            self.assertEqual(labels(checked), [r.label.value for r in checked.result.receipts])
            if checked.reading is not None:
                unread = [p for p in checked.reading.parts if p.kind is PartKind.UNCLASSIFIED]
                self.assertEqual(len(checked.run.unclassified_text), len(unread))
                if unread:
                    self.assertIsNot(checked.check.status, Status.MET)


if __name__ == "__main__":
    unittest.main()
