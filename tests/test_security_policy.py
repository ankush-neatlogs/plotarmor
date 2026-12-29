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
from plotarmor.ingest import read
from plotarmor.interfaces import FoundEffect, ToolTimeout, WriteRefused
from plotarmor.runtime import SqliteEventStore, read_run
from plotarmor.runtime.payloads import is_secret
from plotarmor.schema import VerificationState as V
from plotarmor.shield import SqliteActionStore, settle
from tests.action_store import NOW as CLAIMED_AT
from tests.action_store import action, attempt
from tests.certificate_support import DAY, ORG, PROJECT, START, Project, good_run, key
from tests.ingest.support import context
from tests.runtime_support import MemoryEvents, RuntimeCase

NOW = START + 2 * DAY
KEYS = c.KeyList((key().public,))
SECRET = "synthetic-value-7391"  # made up here, and valid nowhere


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

    NAMES = ("db_password", "openai_api_key", "aws_secret_access_key", "github_token", "pwd")

    def stored(self) -> str:
        return json.dumps([event.to_dict() for event in self.store.events])

    def test_a_secret_under_a_longer_name_never_reaches_the_events(self) -> None:
        for name in (*self.NAMES, "openaiApiKey", "GITHUB-TOKEN", "Proxy-Authorization"):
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

    def test_a_name_that_only_looks_like_a_secret_stays_in_the_record(self) -> None:
        for name in ("next_page_token", "nextPageToken", "pageToken", "sync_token", "input_tokens", "max_tokens",
                     "token_count", "key", "idempotency_key", "order_id", "secretary", "author"):  # fmt: skip
            self.assertFalse(is_secret(name), name)

    def test_the_names_that_were_secrets_before_still_are(self) -> None:
        for name in ("password", "token", "authorization", "x-api-key", "client_secret", "refreshToken", "Set-Cookie",
                     "credentials", "private_key", "bearer_token", "id_token", "session_cookie"):  # fmt: skip
            self.assertTrue(is_secret(name), name)

    @known_gap("SEC-018")
    def test_an_import_takes_out_what_the_recorder_would_take_out(self) -> None:
        call = {"order": "order-1", "password": SECRET, "headers": {"Authorization": f"Bearer {SECRET}"}}
        lines = [
            {"ts": 1, "kind": "tool_call", "call_id": "call-1", "tool": "refund", "arguments": call},
            {"ts": 2, "kind": "tool_result", "call_id": "call-1", "result": {"token": SECRET}, "duration_ms": 1},
        ]
        found = read("\n".join(map(json.dumps, lines)), context("trace.jsonl"))
        kinds = [event.body.kind for event in found.events]
        self.assertEqual(kinds, ["run_started", "tool_call", "tool_result"], found.problems)
        text = json.dumps([event.to_dict() for event in found.events])
        self.assertIn("order-1", text)
        must(SECRET not in text, "an imported event holds a password")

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

    @known_gap("SEC-019")
    def test_the_effects_that_were_read_hold_no_redacted_effect_id(self) -> None:
        read = self.pay().read_effects()
        self.assertEqual(len(read.effects), 1)
        self.assertNotIn(SECRET, str(read.effects[0].fields))
        must(SECRET not in str(self.bodies("effects_read")), "effects_read holds the id of a redacted field")

    @known_gap("SEC-019")
    def test_an_effect_id_with_the_name_of_a_secret_is_not_stored(self) -> None:
        def create_key(name: str) -> dict[str, str]:
            return {"api_key": SECRET, "name": name}

        tool = self.armor.tool(create_key, side_effect="write", effect_id_field="api_key")
        with self.armor.run():
            tool("deploy")
        (result,) = self.bodies("tool_result")
        self.assertEqual(result.result.value, {"name": "deploy"})
        must(result.effect_id != SECRET, "tool_result.effect_id holds an API key")

    @known_gap("SEC-019")
    def test_a_request_for_a_tool_that_is_wrapped_later_is_redacted(self) -> None:
        fields = {"order_id": "order-1", "email": SECRET}
        with self.armor.run(requests=[{"tool": "send", "fields": fields}]):
            tool = self.armor.tool(lambda order_id, email: "sent", name="send", side_effect="write", redact="email")
            tool(**fields)
        self.assertNotIn(SECRET, str(self.bodies("tool_call")))
        must(SECRET not in str(self.bodies("run_started")), "run_started holds a redacted field of a request")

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

    @known_gap("SEC-016")
    def test_a_revocation_that_cannot_be_read_does_not_make_it_valid(self) -> None:
        file = self.revoke()
        self.assertIs(self.state(), V.REVOKED)
        file.write_text(file.read_text(encoding="utf-8")[:-20], encoding="utf-8")
        must(self.state() is not V.VALID, "a damaged revocation file makes a revoked certificate valid")

    @known_gap("SEC-020")
    def test_an_answer_about_another_assessment_does_not_make_it_valid(self) -> None:
        self.revoke()
        self.assertIs(self.state(), V.REVOKED)
        must(self.state("assessment-other") is not V.VALID, "an answer about another assessment counts for this one")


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

    @known_gap("SEC-016")
    def test_a_directory_lists_no_record_of_another_project(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            records, about = DirectoryRecords(folder), Project().assess()
            records.put(ORG, PROJECT, about)
            self.assertEqual(records.list(ORG, PROJECT, s.Assessment).records, (about,))
            for other in self.OTHERS:
                must(not records.list(*other, s.Assessment).records, "a list holds a record of another project")


# --- Actions --------------------------------------------------------------------------------------------


class SettlementTest(unittest.TestCase):
    """SEC-005, SEC-009: what a person decided about a write stays on record."""

    @known_gap("SEC-017")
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
            must(bool(stored.settlements), "the store forgot what a person had decided")
            must(stored.tool == wanted.tool, "the store renamed the tool of a write")


def wanted_place(record: s.ActionRecord) -> tuple[str, str, str, int]:
    return record.org_id, record.project_id, record.action_key, record.slot


if __name__ == "__main__":
    unittest.main()
