from __future__ import annotations

from dataclasses import replace
from typing import Any

from plotarmor._actions import _worded_match
from plotarmor.contract import Status
from plotarmor.interfaces import FoundEffect
from plotarmor.runtime import Armor, to_run
from plotarmor.schema import ContractError, ExternalAction, Request
from tests.runtime_support import RuntimeCase


class WordedFieldsTest(RuntimeCase):
    def make_mail(
        self,
        *,
        worded_by_agent: tuple[str, ...] = (),
        with_worded: bool = True,
    ) -> tuple[Armor, Any]:
        armor = self.make()
        messages: list[dict[str, Any]] = []

        def send(to: str, subject: str, body: str, key: str = "key-1") -> dict[str, Any]:
            message = {"id": f"mail-{len(messages) + 1}", "to": to, "subject": subject, "body": body}
            messages.append(message)
            return message

        def read_back(identity: dict[str, Any]) -> list[FoundEffect]:
            return [
                FoundEffect(
                    message["id"],
                    {key: value for key, value in message.items() if key != "id"},
                    message,
                )
                for message in messages
                if message["to"] == identity["to"]
            ]

        settings: dict[str, Any] = {
            "side_effect": "irreversible",
            "identity_fields": ("to",),
            "content_fields": ("subject", "body"),
            "timeout_ms": 1000,
            "effect_id_field": "id",
            "idempotency": "key",
            "key_argument": "key",
            "not_applicable": {
                "auth": "Synthetic test tool has no credentials.",
                "pagination": "Synthetic test tool has no list pagination.",
                "rate_limits": "Synthetic test tool has no rate limit.",
            },
            "read_back": read_back,
        }
        if with_worded:
            settings["worded_by_agent"] = worded_by_agent
        return armor, armor.tool(send, **settings)

    def check_one(
        self,
        *,
        request_fields: dict[str, Any],
        writes: tuple[tuple[str, str, str], ...],
        count: int = 1,
        worded_by_agent: tuple[str, ...] = (),
        with_worded: bool = True,
        check_settings: dict[str, Any] | None = None,
        additional_requests: tuple[Request, ...] = (),
        final_text: str = "Done.",
        with_cost: bool = False,
    ) -> Any:
        armor, send = self.make_mail(worded_by_agent=worded_by_agent, with_worded=with_worded)
        request = Request("request-1", "ticket", "send", request_fields, count)
        with armor.run(requests=[request, *additional_requests]) as run:
            for number, (to, subject, body) in enumerate(writes, 1):
                send(to, subject, body, f"key-{number}")
            if with_cost:
                run.usage("model", cost_usd=0)
            run.final(final_text)
            run.read_effects()
        return armor.check(run, **(check_settings or {}))

    def test_empty_worded_setting_keeps_definition_hash(self) -> None:
        first, _ = self.make_mail(with_worded=False)
        second, _ = self.make_mail(worded_by_agent=())
        one = first.tools["send"].definition
        two = second.tools["send"].definition
        self.assertEqual(one.digest(), two.digest())
        self.assertNotIn("worded_by_agent", one.to_dict())
        self.assertNotIn("worded_by_agent", two.to_dict())

    def test_changed_worded_text_is_covered_and_shows_both_texts(self) -> None:
        report = self.check_one(
            request_fields={"to": "maya", "subject": "Asked subject", "body": "Asked body"},
            writes=(("maya", "Written subject", "Written body"),),
            worded_by_agent=("subject", "body"),
            final_text="I sent maya.",
            check_settings={"says": {"send": "I sent {to}."}, "max_cost_usd": 1, "tool_cost_usd": 0},
            with_cost=True,
        )
        findings = {finding.check: finding for finding in report.result.findings}
        for check in ("idempotency.no_duplicate_actions",):
            self.assertIs(findings[check].status, Status.MET, findings[check].summary)
        outcome = findings["outcome.requested_effects"]
        self.assertIs(outcome.status, Status.NOT_ASSESSED, outcome.summary)
        self.assertFalse(outcome.required)
        self.assertIn("The agent chose the words of subject and body", outcome.summary)
        self.assertIn("Nobody has compared what they mean", outcome.summary)
        summary = findings["idempotency.no_duplicate_actions"].summary
        self.assertIn("subject and body were worded by the agent", summary)
        for text in ("Asked subject", "Written subject", "Asked body", "Written body"):
            self.assertIn(text, summary)

    def test_same_worded_text_stays_met(self) -> None:
        report = self.check_one(
            request_fields={"to": "maya", "subject": "Same subject", "body": "Same body"},
            writes=(("maya", "Same subject", "Same body"),),
            worded_by_agent=("subject", "body"),
            final_text="I sent maya.",
            check_settings={"says": {"send": "I sent {to}."}, "max_cost_usd": 1, "tool_cost_usd": 0},
            with_cost=True,
        )
        outcome = next(f for f in report.result.findings if f.check == "outcome.requested_effects")
        self.assertIs(outcome.status, Status.MET)
        self.assertTrue(outcome.required)
        self.assertEqual(report.result.verdict.value, "PASS")

    def test_other_words_and_a_contradicted_statement_still_block(self) -> None:
        report = self.check_one(
            request_fields={"to": "maya", "subject": "Asked", "body": "Asked"},
            writes=(("maya", "Changed", "Changed"),),
            worded_by_agent=("subject", "body"),
            final_text="I did not send maya.",
            check_settings={"says": {"send": "I sent {to}."}},
        )
        self.assertEqual(report.result.verdict.value, "BLOCK")

    def test_a_worded_identity_field_matches_but_keeps_the_action_key(self) -> None:
        armor = self.make()
        messages: list[dict[str, Any]] = []

        def send(to: str, subject: str, body: str) -> dict[str, Any]:
            message = {"id": f"mail-{len(messages) + 1}", "to": to, "subject": subject, "body": body}
            messages.append(message)
            return message

        def read_back(identity: dict[str, Any]) -> list[FoundEffect]:
            return [FoundEffect(item["id"], {key: value for key, value in item.items() if key != "id"}, item) for item in messages if item["to"] == identity["to"]]

        tool = armor.tool(
            send,
            side_effect="write",
            identity_fields=("to", "subject"),
            content_fields="body",
            worded_by_agent=("subject", "body"),
            timeout_ms=1000,
            effect_id_field="id",
            read_back=read_back,
        )
        request = Request(
            "request-1", "ticket", "send",
            {"to": "maya@example.com", "subject": "Asked", "body": "Asked"}, 1,
        )
        with armor.run(requests=[request]) as run:
            definition = armor.tools["send"].definition
            before = ExternalAction.of(
                run.context, definition,
                {"to": "maya@example.com", "subject": "Asked", "body": "Asked"},
            )
            exact_definition = replace(definition, worded_by_agent=())
            after = ExternalAction.of(
                run.context, exact_definition,
                {"to": "maya@example.com", "subject": "Asked", "body": "Asked"},
            )
            tool("maya@example.com", "Your refund", "Written body")
            run.final("Done.")
            run.read_effects()
        outcome = next(f for f in armor.check(run).result.findings if f.check == "outcome.requested_effects")
        self.assertIs(outcome.status, Status.NOT_ASSESSED)
        self.assertFalse(outcome.required)
        self.assertEqual(before.key, after.key)

    def test_a_text_field_not_named_as_worded_stays_exact(self) -> None:
        report = self.check_one(
            request_fields={"to": "maya", "subject": "Exact subject", "body": "Exact body"},
            writes=(("maya", "Exact subject", "Other body"),),
            worded_by_agent=("subject",),
        )
        findings = {finding.check: finding for finding in report.result.findings}
        self.assertIs(findings["outcome.requested_effects"].status, Status.NOT_MET)
        self.assertIs(findings["idempotency.no_duplicate_actions"].status, Status.NOT_MET)

    def test_a_mail_to_somebody_else_is_not_covered(self) -> None:
        report = self.check_one(
            request_fields={"to": "maya", "subject": "Asked", "body": "Asked"},
            writes=(("other", "Changed", "Changed"),),
            worded_by_agent=("subject", "body"),
        )
        finding = next(f for f in report.result.findings if f.check == "outcome.requested_effects")
        self.assertIs(finding.status, Status.NOT_MET)
        self.assertIn("no request covers", finding.summary)

    def test_an_amount_stays_exact_when_only_a_note_is_worded(self) -> None:
        armor = self.make()
        made: list[dict[str, Any]] = []

        def charge(order_id: str, amount: int, note: str) -> dict[str, Any]:
            item = {"id": f"charge-{len(made) + 1}", "order_id": order_id, "amount": amount, "note": note}
            made.append(item)
            return item

        def read_back(identity: dict[str, Any]) -> list[FoundEffect]:
            return [FoundEffect(item["id"], {key: value for key, value in item.items() if key != "id"}, item) for item in made if item["order_id"] == identity["order_id"]]

        tool = armor.tool(
            charge,
            side_effect="write",
            identity_fields="order_id",
            content_fields="amount",
            worded_by_agent="amount",
            timeout_ms=1000,
            effect_id_field="id",
            read_back=read_back,
        )
        request = Request("request-1", "ticket", "charge", {"order_id": "order-1", "amount": 50, "note": "Asked"}, 1)
        with armor.run(requests=[request]) as run:
            tool("order-1", 60, "Asked")
            run.final("Done.")
            run.read_effects()
        finding = next(f for f in armor.check(run).result.findings if f.check == "outcome.requested_effects")
        self.assertIs(finding.status, Status.NOT_MET)

    def test_worded_by_agent_rejects_only_all_free_identity_fields(self) -> None:
        armor = self.make()

        def send(to: str, amount: int, subject: str) -> None:
            return None

        armor = self.make()
        armor.tool(
            send,
            side_effect="write",
            identity_fields=("to", "subject"),
            content_fields="amount",
            timeout_ms=1000,
            worded_by_agent="amount",
        )
        armor = self.make()
        armor.tool(
            send,
            side_effect="write",
            identity_fields=("to", "subject"),
            timeout_ms=1000,
            worded_by_agent="to",
        )
        armor = self.make()
        with self.assertRaisesRegex(ContractError, "worded_by_agent.*identity field"):
            armor.tool(send, side_effect="write", identity_fields="to", timeout_ms=1000, worded_by_agent="to")

    def test_one_request_cannot_cover_two_worded_writes(self) -> None:
        report = self.check_one(
            request_fields={"to": "maya", "subject": "Asked", "body": "Asked"},
            writes=(("maya", "First", "First"), ("maya", "Second", "Second")),
            worded_by_agent=("subject", "body"),
        )
        findings = {finding.check: finding for finding in report.result.findings}
        self.assertIs(findings["outcome.requested_effects"].status, Status.NOT_MET)
        self.assertTrue(findings["outcome.requested_effects"].required)
        self.assertIs(findings["idempotency.no_duplicate_actions"].status, Status.NOT_MET)

    def test_exact_words_match_before_a_worded_fallback(self) -> None:
        report = self.check_one(
            request_fields={"to": "maya", "subject": "one", "body": "the asked text"},
            writes=(
                ("maya", "free", "another text"),
                ("maya", "two", "the second text"),
            ),
            worded_by_agent=("subject", "body"),
            additional_requests=(
                Request("request-2", "ticket", "send", {"to": "maya", "subject": "two", "body": "the second text"}, 1),
            ),
        )
        findings = {finding.check: finding for finding in report.result.findings}
        self.assertIs(findings["outcome.requested_effects"].status, Status.NOT_ASSESSED)
        self.assertFalse(findings["outcome.requested_effects"].required)
        self.assertIn("the asked text", findings["idempotency.no_duplicate_actions"].summary)
        self.assertIn("another text", findings["idempotency.no_duplicate_actions"].summary)

    def test_check_and_to_run_accept_worded_fields_for_old_events(self) -> None:
        armor, send = self.make_mail(with_worded=False)
        request = Request("request-1", "ticket", "send", {"to": "maya", "body": "Asked"}, 1)
        with armor.run(requests=[request]) as run:
            send("maya", "Generated subject", "Generated body")
            run.final("Done.")
            run.read_effects()
        events = armor.read(run.id)
        checked = armor.check(run, worded_by_agent={"send": ("subject", "body")})
        rebuilt = to_run(events, worded_by_agent={"send": ("subject", "body")})
        findings = {finding.check: finding for finding in checked.result.findings}
        self.assertIs(findings["outcome.requested_effects"].status, Status.NOT_ASSESSED)
        self.assertFalse(findings["outcome.requested_effects"].required)
        self.assertEqual(rebuilt.policy.worded_by_agent, {"send": ("subject", "body")})
        self.assertNotIn("worded_by_agent", events[0].body.to_dict())

    def test_an_address_a_number_or_an_id_inside_the_words_is_never_a_matter_of_words(self) -> None:
        for asked, written in (
            ("Maya <a@x.test>", "Maya <b@x.test>"),
            ("Maya <a@x.test>", "Maya <a@x.test>, Eve <b@x.test>"),
            ("Dear Maya", "Dear Maya, write to eve@x.test"),
            ("2 000", "20 000"),
            ("Refund of $20.00", "Refund of $200.00"),
            ("Refund for order-100", "Your refund for order-200"),
            ("ticket 14", "ticket 15"),
            ("order 100", "100"),
            ("20 lamps for order 100", "100 lamps for order 20"),
            ("Refund of two thousand dollars", "Refund of three thousand dollars"),
            ("Refund for order-alpha", "Refund for order-beta"),
            ("order-alpha", "order-beta"),
            ("Write to a@x.test", "Write to a\uff20y.test"),
            ("Maya <a @ x.test>", "Maya <b @ x.test>"),
        ):
            with self.subTest(asked, written=written):
                self.assertFalse(_worded_match(asked, written))
        for asked, written in (
            ("Refund", "Your refund"),
            ("Your refund", "Your refund of $20.00 for order-100"),
            ("Refund of $2,000 for order-100", "We refunded 2000 dollars for order-100."),
            ("Questions to a@x.test", "Please write to A@x.test"),
            ("A follow-up for order-100", "Following up on order-100"),
            ("A follow-up for you", "After-care for you"),
        ):
            with self.subTest(asked, written=written):
                self.assertTrue(_worded_match(asked, written))


if __name__ == "__main__":
    import unittest

    unittest.main()
