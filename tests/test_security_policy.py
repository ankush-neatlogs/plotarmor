"""The rules of docs/security.md that no other test proves, and the places where one does not hold yet.

A test under `known_gap` reproduces a real gap and names its card. It is reported as an expected failure.
When the gap is closed the suite fails with an unexpected success: remove the marker then.
"""

from __future__ import annotations

import functools
import json
import logging
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from plotarmor import certificate as c
from plotarmor import schema as s
from plotarmor.cli.records import DirectoryRecords
from plotarmor.contract import Status
from plotarmor.ingest import read
from plotarmor.interfaces import FoundEffect, ToolTimeout, WriteRefused
from plotarmor.runtime import SqliteEventStore, read_run
from plotarmor.runtime.payloads import is_secret, payload, safe_error, without_tokens
from plotarmor.schema import VerificationState as V
from plotarmor.shield import SqliteActionStore, settle
from tests.action_store import NOW as CLAIMED_AT
from tests.action_store import action, attempt
from tests.certificate_support import DAY, ORG, PROJECT, START, Project, good_run, key
from tests.ingest.support import context
from tests.ingest.test_damage import attr, otel, span
from tests.runtime_support import MemoryEvents, RuntimeCase

NOW = START + 2 * DAY
KEYS = c.KeyList((key().public,))
SECRET = "synthetic-value-7391"  # made up here, and valid nowhere
BEGIN = "-----BEGIN"  # apart from the rest, so that scripts/secret_scan.py need not make an exception


class Gap(AssertionError):
    """The rule does not hold."""


def known_gap(card: str) -> Callable[[Callable[[Any], None]], Callable[[Any], None]]:
    """An expected failure, but only by `Gap`. Whatever else goes wrong in the test is an error, or a
    test that no longer reaches the gap would look like one that still finds it."""

    def mark(test: Callable[[Any], None]) -> Callable[[Any], None]:
        @functools.wraps(test)
        def run(self: Any) -> None:
            try:
                test(self)
            except Gap as gap:
                raise Gap(f"{card}: {gap}") from None
            except BaseException as exc:
                self.addCleanup(_raise, exc)  # unittest expects no failure from a cleanup
                raise

        return unittest.expectedFailure(run)

    return mark


def _raise(exc: BaseException) -> None:
    raise exc


def must(holds: bool, gap: str) -> None:
    if not holds:
        raise Gap(gap)


# --- Secrets -------------------------------------------------------------------------------------------


class SecretTest(RuntimeCase):
    """SEC-006: what a tool gets and returns, on its way into the events."""

    NAMES = (
        "db_password", "stripe_api_key", "prod_db_pwd", "openai_api_key", "aws_secret_access_key", "github_token", "pwd",
        "openaiApiKey", "OAuthToken", "GITHUB-TOKEN", "Proxy-Authorization", "http.request.header.authorization",
        "client_secret_value", "password2", "dbpassword", "github_tokens", "userTokens", "tokens", "slacktoken",
    )  # fmt: skip

    def stored(self) -> str:
        return json.dumps([event.to_dict() for event in self.store.events])

    def test_a_secret_under_any_name_for_one_never_reaches_the_events(self) -> None:
        for name in self.NAMES:
            with self.subTest(name):
                self.store = MemoryEvents()
                got: list[Any] = []

                def connect(options: dict[str, Any], got: list[Any] = got) -> Any:
                    got.append(options)
                    if options["order"] == "bad":
                        raise ValueError(f"cannot log in with {SECRET}")
                    return json.dumps(options) if options["order"] == "text" else options

                good = {"order": "order-1", "login": {name: SECRET}}
                request = {"tool": "connect", "fields": {"order": "order-1", name: SECRET}}
                armor = self.make()
                tool = armor.tool(connect, side_effect="read")
                with armor.run(requests=[request]):
                    self.assertEqual(tool(good), good)  # the agent gets all of it
                    tool({**good, "order": "text"})
                    with self.assertRaisesRegex(ValueError, SECRET):
                        tool({**good, "order": "bad"})
                self.assertEqual(got[0], good)  # and so does the tool
                self.assertNotIn(SECRET, self.stored())
                self.assertEqual(self.bodies("tool_call")[0].arguments.removed, (f"options.login.{name}",))
                self.assertEqual([r.status.value for r in self.bodies("tool_result")], ["ok", "ok", "error"])
                self.assertIn("order-1", self.stored())  # the rest is still evidence

    def test_a_name_that_only_speaks_of_a_secret_stays_in_the_record(self) -> None:
        for name in (
            "token_count", "max_tokens", "input_tokens", "cache_read_input_tokens", "maxtokens", "tokens_used", "secretary", "password_policy_url", "next_page_token",
            "nextPageToken", "nextpagetoken", "sync_token", "key", "order_key", "idempotency_key", "aws_access_key_id",
            "payment_authorization", "has_password", "token_type", "author", "monkey",
        ):  # fmt: skip
            self.assertFalse(is_secret(name), name)

    def test_a_number_is_no_token_but_can_be_a_password(self) -> None:
        for value in (900, 0.5, [101, 7592], {"input": 900, "output": 60}):
            self.assertFalse(is_secret("tokens", value), value)
            self.assertFalse(is_secret("spent_by_ana_tokens", value), value)
        for value in ("900", ["900"], [], {"github": "x"}, {"input": 900, "github": "x"}, None):
            self.assertTrue(is_secret("tokens", value), value)
        self.assertTrue(is_secret("password", 123456))
        kept = payload({"usage": {"tokens": {"input": 900}}, "tokens": 5, "password": 123456})
        self.assertEqual((kept.value, kept.removed), ({"usage": {"tokens": {"input": 900}}, "tokens": 5}, ("password",)))

    def test_the_names_that_were_secrets_before_still_are(self) -> None:
        for name in (
            "password", "token", "authorization", "x-api-key", "apikey", "client_secret", "clientsecret", "refreshToken",
            "Set-Cookie", "credentials", "private_key", "bearer_token", "id_token", "session_cookie",
        ):  # fmt: skip
            self.assertTrue(is_secret(name), name)

    def test_a_token_in_free_text_is_taken_out_and_the_text_says_so(self) -> None:
        for text in (
            f"refused: Bearer {SECRET}, try later",
            f"refused: Authorization: Bearer {SECRET}",
            f"refused: authorization=Basic {SECRET}",
            f"refused: {{'Authorization': '{SECRET}', 'Accept': 'json'}}",
            f"refused: GET /orders?auth=bearer%20{SECRET}",
            f"refused: postgresql://admin:{SECRET}@db.example/orders?ssl=1",
            f"refused: https://{SECRET}@git.example/repo.git",
            f"refused: 'Cookie: theme=dark; session={SECRET}'",
            f"refused: {BEGIN} RSA PRIVATE KEY-----\n{SECRET}\n-----END RSA PRIVATE KEY----- in the file",
            f"refused: {BEGIN} PRIVATE KEY-----\\n{SECRET}",
        ):
            with self.subTest(text):
                self.store = MemoryEvents()
                armor = self.make()

                def fetch(note: str, fail: bool) -> str:
                    if fail:
                        raise ConnectionError(note)
                    return note

                tool = armor.tool(fetch, side_effect="read")
                with armor.run() as run:
                    self.assertEqual(tool(text, False), text)
                    with self.assertRaises(ConnectionError):
                        tool(text, True)
                    run.final(text)
                self.assertNotIn(SECRET, self.stored())
                self.assertEqual(self.bodies("tool_call")[0].arguments.removed, ("note",))
                (message,) = self.bodies("message")
                self.assertFalse(message.content.has())  # so its claims are not proven from a part of it
                self.assertTrue(message.content.value.startswith("refused: "))
                self.assertIn("refused: ", self.bodies("tool_result")[1].error.message)

    def test_a_text_without_a_secret_is_whole(self) -> None:
        for text in (
            "The bearer of this voucher gets one refund. Bearer instruments are not accepted.",
            "See https://shop.example:8080/orders/1?by=ana@shop.example or http://ana@shop.example, or write to ana@shop.example",
            "One cookie: chocolate. Your public key is -----BEGIN PUBLIC KEY-----",
        ):
            with self.subTest(text):
                self.assertEqual(payload(text), s.Payload.of(text))

    def test_the_text_patterns_take_linear_time(self) -> None:
        """No clock: a pattern that tried every start against every end would never finish these."""
        for part in ("bearer ", "authorization ", "authorization:", "cookie:a", "a", "a.", "://", "://a:", "://a:b", "-----BEGIN ",
                     f"{BEGIN} PRIVATE KEY-----", f"{BEGIN} PRIVATE KEY", "A PRIVATE KEY"):  # fmt: skip
            without_tokens(part * (2_000_000 // len(part)))

    def test_a_secret_in_a_list_of_names_and_values_is_taken_out(self) -> None:
        headers = [{"name": "Cookie", "value": SECRET}, {"name": "Accept", "value": "json"}]
        pairs = [("X-Api-Key", SECRET), ("Accept", "json")]
        kept = payload({"headers": headers, "pairs": pairs})
        self.assertEqual(kept.value, {
            "headers": [{"name": "Cookie"}, {"name": "Accept", "value": "json"}],
            "pairs": [["X-Api-Key", "[redacted]"], ["Accept", "json"]],
        })  # fmt: skip
        self.assertEqual(kept.removed, ("headers.0.value", "pairs.0.1"))
        for sent in ({"headers": headers}, {"pairs": pairs}):
            error = safe_error("denied", f"refused {SECRET}", sent)
            self.assertNotIn(SECRET, error.message)

    def test_a_payload_that_its_source_had_cut_shows_what_was_taken_out(self) -> None:
        kept = payload({"order": "order-1", "login": {"db_password": SECRET}, "note": f"Bearer {SECRET}"}, clipped=True)
        self.assertIs(kept.state, s.PayloadState.CLIPPED)
        self.assertEqual(kept.value, {"order": "order-1", "login": {"db_password": "[redacted]"}, "note": "Bearer [redacted]"})
        # A list of gaps would say that the rest is whole, and nobody knows where the source cut it.
        self.assertEqual((kept.removed, kept.has("order")), ((), False))
        large = payload({"password": SECRET, "text": "x" * 300_000}, clipped=True)
        self.assertEqual((large.state, large.removed), (s.PayloadState.TOO_LARGE, ("password",)))

    def test_an_import_takes_out_what_the_recorder_takes_out(self) -> None:
        call = {"order": "order-1", "db_password": SECRET, "headers": {"Authorization": f"Bearer {SECRET}"}}
        asked = [{"id": "r1", "source": "ticket", "tool": "refund", "fields": {"order": "order-1", "pwd": SECRET}, "count": 1}]
        effect = {"id": "e1", "tool": "refund", "fields": {"order": "order-1", "apiKey": SECRET}}
        lines: list[dict[str, Any]] = [
            {"ts": 1, "kind": "requests", "requests": asked},
            {"ts": 2, "kind": "tool_call", "call_id": "call-1", "tool": "refund", "arguments": call},
            {"ts": 3, "kind": "tool_result", "call_id": "call-1", "result": {"token": SECRET, "ok": True}, "duration_ms": 1},
            {"ts": 4, "kind": "tool_call", "call_id": "call-2", "tool": "refund", "arguments": json.dumps(call)},
            {"ts": 5, "kind": "tool_result", "call_id": "call-2", "status": "error", "duration_ms": 1,
             "error": {"code": "denied", "message": f"no login with {SECRET}"}},
            {"ts": 6, "kind": "tool_call", "call_id": "call-3", "tool": "refund", "arguments": {"order": "order-1"}},
            {"ts": 7, "kind": "tool_result", "call_id": "call-3", "status": "error", "duration_ms": 1,
             "error": {"code": "denied", "message": f"sent Authorization: Bearer {SECRET}"}},
            {"ts": 8, "kind": "tool_call", "call_id": "call-4", "tool": "refund", "arguments": call, "clipped": True},
            {"ts": 9, "kind": "effects_read", "tools": ["refund"], "effects": [effect]},
            {"ts": 10, "kind": "message", "role": "assistant", "message": f"I used Bearer {SECRET}.", "final": True},
        ]  # fmt: skip
        found = read("\n".join(map(json.dumps, lines)), context("trace.jsonl"))
        bodies = [event.body for event in found.events]
        self.assertEqual(
            sorted(body.kind for body in bodies),
            sorted(["run_started", *["tool_call"] * 4, *["tool_result"] * 3, "effects_read", "message"]),
            found.problems,
        )
        self.assertNotIn(SECRET, json.dumps([event.to_dict() for event in found.events]) + str(found.problems))
        calls = {body.call_id: body for body in bodies if isinstance(body, s.ToolCall)}
        for call_id in ("call-1", "call-2"):
            self.assertEqual(calls[call_id].arguments.value, {"order": "order-1", "headers": {}})
            self.assertEqual(set(calls[call_id].arguments.removed), {"db_password", "headers.Authorization"})
        self.assertIs(calls["call-4"].arguments.state, s.PayloadState.CLIPPED)
        errors = {b.call_id: b.error for b in bodies if isinstance(b, s.ToolResult) and b.error is not None}
        self.assertEqual({(e.code, e.message.replace("[redacted]", "*")) for e in errors.values()},
                         {("denied", "no login with*"), ("denied", "sent Authorization: *")})  # fmt: skip

    def test_an_opentelemetry_import_keeps_to_the_same_rule(self) -> None:
        arguments = json.dumps({"order": "order-1", "github_token": SECRET})
        attributes = [
            attr("gen_ai.operation.name", "execute_tool"), attr("gen_ai.tool.name", "refund"),
            attr("gen_ai.tool.call.id", "call-1"), attr("gen_ai.tool.call.arguments", arguments),
            attr("gen_ai.tool.call.result", json.dumps({"note": f"Bearer {SECRET}"})),
        ]  # fmt: skip
        found = read(otel([span("s1", attributes)]), context("trace.json"))
        self.assertEqual([e.body.kind for e in found.events], ["run_started", "tool_call", "tool_result"], found.problems)
        text = json.dumps([event.to_dict() for event in found.events])
        self.assertIn("order-1", text)
        self.assertNotIn(SECRET, text)

    def test_a_seen_effect_id_is_removed_from_a_later_error(self) -> None:
        previous = "abc-123"

        def send(order_id: str, card_ref: str) -> str:
            if card_ref == "new-card":
                raise ValueError(f"card_ref {previous} exists already")
            return card_ref

        armor = self.make()
        tool = armor.tool(
            send,
            side_effect="write",
            identity_fields="order_id",
            effect_id_field="card_ref",
            redact="card_ref",
            timeout_ms=1,
            read_back=lambda _: [],
        )
        with armor.run():
            self.assertEqual(tool("order-1", previous), previous)
            with self.assertRaises(ValueError):
                tool("order-1", "new-card")
        result = [body for body in self.bodies("tool_result") if body.error is not None][-1]
        self.assertNotIn(previous, result.error.message)
        self.assertIn("[redacted]", result.error.message)

    def pay(self) -> Any:
        """A payment whose answer is lost. The owner keeps the reference of the card out of the record."""
        made: list[dict[str, str]] = []

        def pay(order_id: str) -> dict[str, str]:
            made.append({"card_ref": SECRET, "order_id": order_id})
            raise ToolTimeout("no answer")

        armor = self.make(mode="guard", actions=self.path.with_name("claims.db"))
        tool = armor.tool(
            pay, side_effect="irreversible", identity_fields="order_id", timeout_ms=1, effect_id_field="card_ref",
            redact="card_ref", read_back=lambda _: [FoundEffect(m["card_ref"], m, m) for m in made],
        )  # fmt: skip
        with armor.run(task_id="ticket-1") as run:
            with self.assertRaises(ToolTimeout):
                tool("order-1")
            self.assertEqual(tool("order-1")["card_ref"], SECRET)
        self.assertEqual(len(made), 1)
        return run

    @known_gap("SEC-019")
    def test_the_decision_of_the_shield_holds_no_redacted_effect_id(self) -> None:
        self.pay()
        decisions = [body.to_dict() for body in self.bodies("shield_decision")]
        self.assertEqual([body["decision"] for body in decisions], ["run", "replay"])
        must(SECRET not in str(decisions), "shield_decision holds the id of a redacted field")

    def test_the_effects_that_were_read_hold_no_redacted_effect_id(self) -> None:
        read = self.pay().read_effects()
        self.assertEqual(len(read.effects), 1)
        self.assertNotIn(SECRET, str(read.effects[0].fields))
        must(SECRET not in str(self.bodies("effects_read")), "effects_read holds the id of a redacted field")

    def test_an_effect_id_with_the_name_of_a_secret_is_not_stored(self) -> None:
        def create_key(name: str) -> dict[str, str]:
            return {"api_key": SECRET, "name": name}

        tool = self.armor.tool(create_key, side_effect="write", effect_id_field="api_key")
        with self.armor.run():
            tool("deploy")
        (result,) = self.bodies("tool_result")
        self.assertEqual(result.result.value, {"name": "deploy"})
        must(result.effect_id != SECRET, "tool_result.effect_id holds an API key")

    def test_a_request_for_a_tool_that_is_wrapped_later_is_stored_without_its_fields(self) -> None:
        """When the run starts, nobody knows yet which of them the owner keeps out of the record."""
        fields = {"order_id": "order-1", "email": SECRET}
        with self.assertLogs("plotarmor", logging.WARNING) as logged:
            run = self.armor.run(requests=[{"tool": "send_late", "fields": fields}])
        self.assertIn("The requests for send_late are recorded without their fields", logged.output[0])
        self.assertNotIn(SECRET, str(logged.output))
        with run:
            tool = self.armor.tool(
                lambda order_id, email: "sent", name="send_late", side_effect="write", redact="email",
                identity_fields="order_id", timeout_ms=1, read_back=lambda _: [FoundEffect("mail-1", fields)],
            )  # fmt: skip
            tool(**fields)
        self.assertEqual(run.context.requests[0].fields, fields)  # the Shield still knows what was asked for
        self.assertNotIn(SECRET, self.stored())
        (request,) = self.bodies("run_started")[0].context.requests
        self.assertEqual((request.tool, request.count, request.fields), ("send_late", 1, {}))
        answers = {answer.check: answer.status for answer in self.armor.check(run).answers}
        self.assertIs(answers["outcome.requested_effects"], Status.NOT_ASSESSED)  # missing evidence is no pass

    def test_a_request_for_a_tool_of_a_sub_agent_is_whole_but_for_what_that_agent_hides(self) -> None:
        mail = self.make()
        mail.tool(lambda order_id, email: "sent", name="send_mail", side_effect="write", redact="email")
        fields = {"order_id": "order-1", "email": SECRET}
        with self.armor.run(requests=[{"tool": "send_mail", "fields": fields}]):
            pass
        (request,) = self.bodies("run_started")[0].context.requests
        self.assertEqual(request.fields, {"order_id": "order-1"})

    def test_a_tool_of_another_project_says_nothing_about_a_request_here(self) -> None:
        """It has the same name, and its owner hides nothing. Here the email may be secret."""
        for place in ({"organization": "org-other"}, {"project": "other"}):
            self.make(**place).tool(lambda order_id, email: "sent", name="send_offer", side_effect="write")
        fields = {"order_id": "order-1", "email": SECRET}
        with self.assertLogs("plotarmor", logging.WARNING), self.armor.run(requests=[{"tool": "send_offer", "fields": fields}]):
            pass
        (request,) = self.bodies("run_started")[0].context.requests
        self.assertEqual(request.fields, {})

    @known_gap("SEC-019")
    def test_the_log_holds_no_text_of_a_store_that_fails(self) -> None:
        class Store:
            def claim(self, action: s.ExternalAction, *_: Any) -> Any:
                raise OSError(f"cannot insert {action.to_dict()}")

        armor = self.make(mode="guard", actions=Store())

        def send(order_id: str, email: str) -> str:
            return "sent"

        tool = armor.tool(
            send, side_effect="write", identity_fields="order_id", content_fields="email", redact="email", timeout_ms=1,
        )  # fmt: skip
        with self.assertLogs("plotarmor.shield", logging.WARNING) as logged, armor.run(task_id="ticket-1"):
            with self.assertRaises(WriteRefused) as refused:
                tool("order-1", SECRET)
        self.assertNotIn(SECRET, str(refused.exception) + self.stored())
        must(SECRET not in str(logged.output), "the log holds a redacted value")


# --- Certificates ----------------------------------------------------------------------------------------


class RevokedTest(unittest.TestCase):
    """SEC-003: a revoked certificate counts nowhere. tests/test_drift.py proves it for production."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.records = DirectoryRecords(folder.name)
        self.project = Project()
        certificate = self.project.certificate()
        self.about = certificate.assessment
        self.signed = self.project.sign(certificate, key())
        self.records.put(ORG, PROJECT, self.about)

    def revoke(self) -> Path:
        c.revoke(self.records, ORG, PROJECT, self.about.assessment_id, at_ms=NOW, actor="ana", reason="Wrong tool.")
        (file,) = (self.records.directory / "records" / "Revocation").iterdir()
        return file

    def ask(self, assessment_id: str) -> c.Revocations | None:
        return c.revocations_of(self.records, ORG, PROJECT, assessment_id, NOW)

    def state(self, assessment_id: str | None = None) -> V:
        revocations = self.ask(assessment_id or self.about.assessment_id)
        return c.verify(self.signed, KEYS, NOW, revocations, c.Expected(ORG, PROJECT)).state

    def test_no_reader_takes_a_revoked_certificate(self) -> None:
        def states() -> list[tuple[V, bool]]:
            asked = self.ask(self.about.assessment_id)
            opened, certificate = c.open_certificate(self.signed, KEYS, NOW, asked)
            found = c.resolve(
                [self.signed], KEYS, NOW, self.ask, org_id=ORG, project_id=PROJECT, agent=self.about.agent
            )
            assert found is not None
            files = c.bundle.build(self.signed, self.project.evidence(), key())
            bundle = c.bundle.check(files, KEYS, NOW, asked)
            return [
                (self.state(), self.state() is V.VALID),
                (opened.state, certificate is not None),
                (found.verification.state, found.certificate is not None),
                (bundle.verification.state, bundle.certified),
            ]

        self.assertEqual(states(), [(V.VALID, True)] * 4)
        self.revoke()
        self.assertEqual(states(), [(V.REVOKED, False)] * 4)

    def test_the_same_assessment_signed_again_stays_revoked(self) -> None:
        self.revoke()
        again = c.issue(self.about, NOW - 1)
        assert again is not None
        self.signed = self.project.sign(again, key())
        self.assertIs(self.state(), V.REVOKED)

    def test_a_revocation_that_cannot_be_read_does_not_make_it_valid(self) -> None:
        file = self.revoke()
        self.assertIs(self.state(), V.REVOKED)
        file.write_text(file.read_text(encoding="utf-8")[:-20], encoding="utf-8")
        self.assertIs(self.state(), V.REVOCATION_UNKNOWN)

    def test_an_old_unscoped_empty_answer_does_not_make_it_valid(self) -> None:
        self.revoke()
        for given in (c.Revocations(ORG, PROJECT, NOW), c.Revocations.from_dict({
            "org_id": ORG, "project_id": PROJECT, "at_ms": NOW, "items": [],
        })):
            with self.subTest(given=given):
                answer = c.verify(self.signed, KEYS, NOW, given)
                self.assertIs(answer.state, V.REVOCATION_UNKNOWN)
                self.assertIn("revocations_of", answer.reason)

    def test_scoped_answers_and_explicit_project_lists_keep_their_meaning(self) -> None:
        scoped = c.Revocations(ORG, PROJECT, NOW, assessment_id=self.about.assessment_id)
        project = c.Revocations(ORG, PROJECT, NOW, project_wide=True)
        for given in (scoped, c.Revocations.from_dict(scoped.to_dict()), project):
            with self.subTest(given=given):
                self.assertIs(c.verify(self.signed, KEYS, NOW, given).state, V.VALID)
        self.revoke()
        self.assertIs(c.verify(self.signed, KEYS, NOW, project).state, V.VALID)
        found = self.ask(self.about.assessment_id)
        assert found is not None
        project = replace(project, items=found.items)
        self.assertIs(c.verify(self.signed, KEYS, NOW, project).state, V.REVOKED)

    def test_a_project_list_cannot_also_name_one_assessment(self) -> None:
        with self.assertRaises(s.ContractError):
            c.Revocations(ORG, PROJECT, NOW, assessment_id=self.about.assessment_id, project_wide=True)

    def test_an_answer_about_another_assessment_does_not_make_it_valid(self) -> None:
        self.revoke()
        self.assertIs(self.state(), V.REVOKED)
        self.assertIs(self.state("assessment-other"), V.REVOCATION_UNKNOWN)


# --- Projects --------------------------------------------------------------------------------------------


class ProjectTest(unittest.TestCase):
    """SEC-004: evidence of one project cannot be reached from another one that shares the store."""

    OTHERS = ((ORG, "project-other"), ("org-other", PROJECT))

    def test_two_projects_with_the_same_run_id_in_one_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = SqliteEventStore(Path(folder, "events.db"))
            self.addCleanup(store.close)
            for event in good_run("run-1"):
                store.append(event)
            self.assertEqual(len(list(read_run(store, ORG, PROJECT, "run-1"))), len(good_run("run-1")))
            for other in self.OTHERS:
                self.assertEqual(list(read_run(store, *other, "run-1")), [])

    def test_a_certificate_cannot_rest_on_the_evidence_of_another_project(self) -> None:
        project = Project()
        certificate = project.certificate()
        c.sign(certificate, key(), project.evidence())  # with its own it can
        for other in self.OTHERS:
            evidence = c.StoredEvidence(project.events, project.records, *other)
            self.assertIsNone(evidence.event("run-1", 1))
            with self.assertRaisesRegex(s.ContractError, "its evidence is not there"):
                c.sign(certificate, key(), evidence)

    def test_a_directory_gives_and_takes_no_record_of_another_project(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            records, about = DirectoryRecords(folder), Project().assess()
            for other in self.OTHERS:
                with self.assertRaisesRegex(s.ContractError, "another organization or project"):
                    records.put(*other, about)
            records.put(ORG, PROJECT, about)
            self.assertEqual(records.get(ORG, PROJECT, s.Assessment, about.assessment_id), about)
            for other in self.OTHERS:
                self.assertIsNone(records.get(*other, s.Assessment, about.assessment_id))

    def test_a_directory_lists_no_record_of_another_project(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            records, about = DirectoryRecords(folder), Project().assess()
            records.put(ORG, PROJECT, about)
            self.assertEqual(records.list(ORG, PROJECT, s.Assessment).records, (about,))
            for other in self.OTHERS:
                self.assertEqual(records.list(*other, s.Assessment).records, ())


# --- Actions --------------------------------------------------------------------------------------------


class SettlementTest(unittest.TestCase):
    """SEC-005, SEC-009: what a person decided about a write stays on record."""

    def test_a_caller_cannot_drop_a_settlement_or_rename_the_write(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = SqliteActionStore(Path(folder, "claims.db"))
            self.addCleanup(store.close)
            wanted = action()
            first = store.claim(wanted, replace(attempt(), settles_at_ms=CLAIMED_AT), CLAIMED_AT).record
            settle(store, *wanted_place(first), happened=False, person="ana", reason="Not in the dashboard.")
            again = store.claim(wanted, attempt("call-2"), CLAIMED_AT).record
            self.assertEqual([said.person for said in again.settlements], ["ana"])
            forged = replace(again, settlements=(), tool="another_tool")
            ended = store.finish(
                forged, s.ActionState.DONE, CLAIMED_AT, confirmed_by=s.ConfirmedBy.RESPONSE, effect_id="refund-1"
            )
            (stored,) = store.find(first.org_id, first.project_id, first.action_key)
            self.assertTrue(ended or stored.settlements)
            self.assertEqual([said.person for said in stored.settlements], ["ana"])
            self.assertEqual(stored.tool, wanted.tool)


def wanted_place(record: s.ActionRecord) -> tuple[str, str, str, int]:
    return record.org_id, record.project_id, record.action_key, record.slot


if __name__ == "__main__":
    unittest.main()
