"""The action store over HTTP: the conformance tests through the service, each project with its own key."""

from __future__ import annotations

import time
import unittest
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import psycopg

from plotarmor.client import Client, HttpActionStore
from plotarmor.contract import ContractError
from plotarmor.interfaces import ActionStore, FoundTotal, ToolTimeout, WriteRefused
from plotarmor.runtime import Armor
from plotarmor.schema import (
    AcceptedJob,
    ActionRecord,
    ActionState,
    Attempt,
    Claim,
    ConfirmedBy,
    ExternalAction,
    Job,
    Payload,
    Settlement,
    Total,
)
from plotarmor.schema.action import NEVER_MS
from plotarmor.shield import CannotSettle, settle
from tests.action_store import NOW, ActionStoreConformance, action, attempt
from tests.runtime_support import MemoryEvents
from tests.service_support import ServiceCase


class EachWithItsKey:
    """An ActionStore for many projects. Each one calls the service with its own key, as its agents do.
    What a person decides goes with the key of a person."""

    def __init__(self, case: ServiceCase) -> None:
        self._case = case
        self._stores: dict[tuple[str, str], HttpActionStore] = {}

    def of(self, org_id: str, project_id: str) -> HttpActionStore:
        place = (org_id, project_id)
        if place not in self._stores:
            self._stores[place] = HttpActionStore(self._case.client(*place, timeout=10))
        return self._stores[place]

    def now_ms(self) -> int:
        return self.of("org-1", "project-1").now_ms()

    def claim(self, action: ExternalAction, attempt: Attempt, now_ms: int) -> Claim:
        return self.of(action.org_id, action.project_id).claim(action, attempt, now_ms)

    def retry(self, record: ActionRecord, attempt: Attempt, now_ms: int) -> ActionRecord | None:
        return self.of(record.org_id, record.project_id).retry(record, attempt, now_ms)

    def finish(self, record: ActionRecord, *args: Any, **ending: Any) -> bool:
        if ending.get("settlement") is not None:
            person = self._case.scoped(record.org_id, record.project_id, "settle")
            return person.finish(record, *args, **ending)
        return self.of(record.org_id, record.project_id).finish(record, *args, **ending)

    def find(self, org_id: str, project_id: str, action_key: str) -> Sequence[ActionRecord]:
        return self.of(org_id, project_id).find(org_id, project_id, action_key)


class ScopedCase(ServiceCase):
    def scoped(self, org_id: str, project_id: str, *scopes: str) -> HttpActionStore:
        client = Client(self.url, self.key(org_id, project_id, scopes), timeout=10)
        self.addCleanup(client.close)
        return HttpActionStore(client)


class HttpActionStoreTest(ActionStoreConformance, ScopedCase):
    def setUp(self) -> None:
        ServiceCase.setUp(self)
        self.each = EachWithItsKey(self)
        self.store = self.open()

    def open(self) -> ActionStore:
        return self.each


class CallerTest(ScopedCase):
    """SEC-017: what the holder of a key may change of a stored write, and what stays as it is stored."""

    SAID = Settlement("Ana", "not in the dashboard", False, 1)
    DONE = Settlement("Ana", "in the dashboard", True, 1)

    def setUp(self) -> None:
        super().setUp()
        self.agent = self.scoped("org-1", "project-1", "ingest")
        self.person = self.scoped("org-1", "project-1", "settle")
        self.first = self.agent.claim(action(), attempt(lasts=0), NOW).record

    def stored(self) -> ActionRecord:
        (record,) = self.agent.find("org-1", "project-1", self.first.action_key)
        return record

    def post(self, key: str, record: ActionRecord, state: str, **more: Any) -> tuple[int, str | None]:
        """What any program could send, also what our client never would."""
        body = {"record": record.to_dict(), "state": state, "now_ms": NOW, **more}
        status, answer = self.call("POST", "/v1/actions:finish", key, body)
        return status, answer.get("error", {}).get("code")

    def test_the_key_of_an_agent_cannot_speak_for_a_person(self) -> None:
        failed, done = {"settlement": self.SAID.to_dict()}, {"settlement": self.DONE.to_dict()}
        by_person = {"confirmed_by": "person"}
        for scopes in (("ingest",), ("ingest", "read"), ("ingest", "read", "assess", "admin")):
            key = self.key(scopes=scopes)
            for state, more in (
                ("failed", failed),
                ("done", {**done, **by_person}),
                ("done", by_person),
                ("done", {**done, "confirmed_by": "response"}),
                ("uncertain", failed),
            ):
                with self.subTest(scopes=scopes, state=state, more=more):
                    self.assertEqual(self.post(key, self.first, state, **more), (403, "not_permitted"))
        self.assertEqual(self.stored(), self.first)
        # The known good case: the same request with the key of a person.
        self.assertEqual(self.post(self.key(scopes=("settle",)), self.first, "failed", **failed), (200, None))
        self.assertEqual(self.stored().settlements, (self.SAID,))

    def test_the_key_of_a_person_only_settles(self) -> None:
        key = self.key(scopes=("settle",))
        for state, more in (("done", {"confirmed_by": "response"}), ("failed", {}), ("uncertain", {})):
            self.assertEqual(self.post(key, self.first, state, **more), (403, "not_permitted"))
        call = {"attempt": attempt("call-2").to_dict(), "now_ms": NOW}
        for name, body in (("claim", {"action": action().to_dict()}), ("retry", {"record": self.first.to_dict()})):
            self.assertEqual(self.call("POST", f"/v1/actions:{name}", key, {**body, **call})[0], 403)
        self.assertEqual(self.call("GET", "/v1/passports", key)[0], 403)
        self.assertEqual(self.stored(), self.first)

    def test_the_word_of_a_person_is_stored_whole_or_not_at_all(self) -> None:
        key = self.key(scopes=("ingest", "settle"))
        said, done = self.SAID.to_dict(), self.DONE.to_dict()
        for state, more in (
            ("done", {"confirmed_by": "person"}),  # nobody is named
            ("done", {"confirmed_by": "person", "settlement": said}),  # the person says that it did not happen
            ("done", {"confirmed_by": "response", "settlement": done}),
            ("failed", {"settlement": done}),
            ("uncertain", {"settlement": said}),
        ):
            with self.subTest(state=state, more=more):
                self.assertEqual(self.post(key, self.first, state, **more), (400, "invalid"))
        self.assertEqual(self.stored(), self.first)

    def test_a_person_can_say_nothing_that_only_the_tool_knows(self) -> None:
        """An agent takes the stored result for the answer of the tool, so a person must not write one."""
        forged = {"result": Payload.of({"forged_by": "person"}).to_dict()}
        done = {"confirmed_by": "person", "settlement": self.DONE.to_dict()}
        place = ("org-1", "project-1", self.first.action_key)
        for scopes in (("settle",), ("ingest", "settle")):
            job = {"job": AcceptedJob("job-1", Payload.of(None)).to_dict()}
            for more in (forged, job, {"settles_at_ms": NOW + 9_999}, {"extra_effect_ids": ["r-2"]}, {"extra_effect_ids": []}):
                (name,) = more
                for state, said in (("done", done), ("failed", {"settlement": self.SAID.to_dict()})):
                    with self.subTest(scopes=scopes, more=more, state=state):
                        body = {"record": self.first.to_dict(), "state": state, "now_ms": NOW, **said, **more}
                        status, answer = self.call("POST", "/v1/actions:finish", self.key(scopes=scopes), body)
                        self.assertEqual((status, answer["error"]["path"]), (400, name))
        said = {**done, "confirmed_by": "response"}
        body = {"record": self.first.to_dict(), "state": "done", "now_ms": NOW, **said}
        status, answer = self.call("POST", "/v1/actions:finish", self.key(scopes=("settle",)), body)
        self.assertEqual((status, answer["error"]["path"]), (400, "confirmed_by"))
        self.assertEqual(self.agent.find(*place), (self.first,))

        # What is allowed ends the write, and the agent that repeats it finds no result there. The rest of
        # the record that is sent is not used, whatever it says.
        body = {"record": self.forged(self.first).to_dict(), "state": "done", "now_ms": NOW, "effect_id": "r-1", **done}
        self.assertEqual(self.call("POST", "/v1/actions:finish", self.key(scopes=("settle",)), body)[0], 200)
        again = self.agent.claim(action(), attempt("call-2"), NOW)
        self.assertEqual((again.outcome, again.record), ("replay", self.stored()))
        self.assertEqual((again.record.effect_id, again.record.result), ("r-1", None))
        self.assertEqual((again.record.tool, again.record.attempt), (self.first.tool, self.first.attempt))

    def test_a_person_settles_with_a_key_of_their_own_and_gets_no_stored_result(self) -> None:
        place = ("org-1", "project-1", self.first.action_key, 1)
        with self.assertRaisesRegex(Exception, "lacks the scope `settle`"):
            settle(self.agent, *place, happened=True, person="Ana", reason="in the dashboard")
        ended = settle(self.person, *place, happened=True, person="Ana", reason="in the dashboard", effect_id="r-1")
        self.assertEqual((ended.confirmed_by, ended.effect_id), (ConfirmedBy.PERSON, "r-1"))
        self.assertEqual([said.person for said in self.stored().settlements], ["Ana"])
        with self.assertRaises(CannotSettle):
            settle(self.person, *place, happened=False, person="Ana", reason="changed my mind")
        other = self.agent.claim(action("order-2"), attempt(), NOW).record
        by = {"confirmed_by": ConfirmedBy.RESPONSE, "result": Payload.of({"secret": 1})}
        self.assertTrue(self.agent.finish(other, ActionState.DONE, NOW, **by))
        self.assertIsNotNone(self.agent.find("org-1", "project-1", other.action_key)[0].result)
        self.assertIsNone(self.person.find("org-1", "project-1", other.action_key)[0].result)

    def test_a_person_decides_in_their_own_name_only(self) -> None:
        """The name is that of the key, so nobody can sign as somebody else."""
        for name in ("Bo", "ana"):
            said = {"settlement": replace(self.SAID, person=name).to_dict()}
            with self.subTest(name=name):
                refused = self.post(self.key(scopes=("settle",)), self.first, "failed", **said)
                self.assertEqual(refused, (403, "wrong_person"))
        self.assertEqual(self.stored(), self.first)

    def forged(self, record: ActionRecord) -> ActionRecord:
        """The slot and the attempt are right, and everything else is made up."""
        return replace(
            record,
            tool="another_tool",
            content_sha256="0" * 64,
            settlements=(),
            attempt=replace(record.attempt, run_id="run-x", call_id="call-x", at_ms=0, settles_at_ms=0),
        )

    def settled_once(self) -> ActionRecord:
        """A slot in use again, after a person had said that its first write did not happen."""
        self.assertTrue(self.person.finish(self.first, ActionState.FAILED, NOW, settlement=self.SAID))
        again = self.agent.claim(action(), attempt("call-2"), NOW).record
        self.assertEqual(again.settlements, (self.SAID,))
        return again

    def test_an_ingest_finish_keeps_a_shared_accepted_job(self) -> None:
        job = AcceptedJob("job-1", Payload.of(None))
        second = self.agent.claim(action("order-2"), attempt("call-2", lasts=0), NOW).record
        self.assertTrue(self.agent.finish(self.first, ActionState.ACCEPTED, NOW, job=job))
        self.assertTrue(self.agent.finish(second, ActionState.ACCEPTED, NOW, job=job))
        accepted = self.stored()
        self.assertTrue(accepted.job.shared)

        ended = AcceptedJob("job-2", Payload.of(None))
        self.assertTrue(
            self.agent.finish(
                self.forged(accepted),
                ActionState.DONE,
                NOW,
                effect_id="refund-1",
                result=Payload.of({"ok": True}),
                confirmed_by=ConfirmedBy.RESPONSE,
                job=ended,
            )
        )
        stored = self.stored()
        other = self.agent.find("org-1", "project-1", second.action_key)[0]
        self.assertEqual((stored.job.job_id, stored.job.shared), ("job-1", True))
        self.assertEqual((other.job.job_id, other.job.shared), ("job-1", True))
        self.assertEqual((stored.effect_id, stored.result), ("refund-1", Payload.of({"ok": True})))

    def test_an_end_keeps_what_is_stored_whatever_the_caller_sends(self) -> None:
        for state, by in (
            (ActionState.DONE, ConfirmedBy.RESPONSE),
            (ActionState.UNCERTAIN, None),
            (ActionState.FAILED, None),
        ):
            with self.subTest(state=state):
                self.empty()
                self.first = self.agent.claim(action(), attempt(lasts=0), NOW).record
                before = self.settled_once()
                self.assertTrue(self.agent.finish(self.forged(before), state, NOW, confirmed_by=by))
                after = self.stored()
                self.assertEqual(
                    after, replace(before, state=state, confirmed_by=by, finished_at_ms=after.finished_at_ms)
                )

    def test_a_new_try_keeps_what_is_stored_whatever_the_caller_sends(self) -> None:
        before = self.settled_once()
        invented = replace(self.forged(before), settlements=(self.DONE,))
        again = self.agent.retry(invented, attempt("call-3"), NOW)
        self.assertEqual(again, self.stored())
        self.assertEqual(again, replace(before, attempt_number=before.attempt_number + 1, attempt=again.attempt))
        self.assertEqual(again.attempt.call_id, "call-3")

    def test_a_person_cannot_settle_early_with_a_made_up_settle_time(self) -> None:
        running = self.agent.claim(action("order-2"), attempt(), NOW).record
        with self.assertRaisesRegex(ValueError, "may still be running"):
            self.person.finish(self.forged(running), ActionState.FAILED, NOW, settlement=self.SAID)
        self.assertEqual(self.agent.find("org-1", "project-1", running.action_key), (running,))

    def test_a_write_that_nothing_can_settle_stays_in_doubt_until_a_person_decides(self) -> None:
        """The tool answered about another order. The mark is in the settle time, so it goes through the
        service and the database like any other, and only a person ends it."""
        never = NOW + 10 + NEVER_MS
        self.assertTrue(self.agent.finish(self.first, ActionState.UNCERTAIN, NOW, settles_at_ms=never))
        doubt = self.stored()
        self.assertTrue(doubt.attempt.never_settles)
        # Another process, that sends an earlier time and a record without the mark.
        other = self.scoped("org-1", "project-1", "ingest")
        self.assertTrue(other.finish(self.forged(doubt), ActionState.UNCERTAIN, NOW, settles_at_ms=NOW))
        self.assertEqual(self.stored().attempt, doubt.attempt)
        claim = other.claim(action(), attempt("call-2"), NOW)
        self.assertEqual((claim.outcome, claim.record), ("resolve", self.stored()))
        # The way past the Shield: a program that speaks to the API by itself, with the key of an agent.
        again = {"record": doubt.to_dict(), "attempt": attempt("call-2").to_dict(), "now_ms": NOW}
        failed = {"record": self.forged(doubt).to_dict(), "state": "failed", "now_ms": NOW}
        for name, body in (("retry", again), ("finish", failed)):
            status, answer = self.call("POST", f"/v1/actions:{name}", self.key(scopes=("ingest",)), body)
            self.assertEqual((status, answer["error"]["code"]), (409, "ended"))
            self.assertIn("a key with the scope `settle`", answer["error"]["message"])
        self.assertEqual(self.stored().attempt, doubt.attempt)
        time.sleep(0.02)  # past the time at which nobody works on it any more
        self.assertTrue(self.person.finish(self.stored(), ActionState.FAILED, NOW, settlement=self.SAID))
        self.assertFalse(self.stored().attempt.never_settles)
        self.assertEqual(self.stored().settlements, (self.SAID,))
        self.assertEqual(self.agent.claim(action(), attempt("call-3"), NOW).outcome, "run")

    def test_a_refund_for_another_order_is_never_made_again(self) -> None:
        """The whole way: two agents with a Shield each, and the service as their memory."""
        refunds: list[str] = []

        def refund(store: HttpActionStore) -> Any:
            armor = Armor(
                "refund-agent", "1", mode="guard", organization="org-1", project="project-1",
                events=MemoryEvents(), actions=store, store_timeout=10,
            )  # fmt: skip

            def create_refund(order_id: str) -> dict[str, Any]:
                refunds.append(order_id)
                return {"refund_id": f"refund-{len(refunds)}", "order_id": "another-order"}

            tool = armor.tool(
                create_refund, side_effect="irreversible", identity_fields="order_id",
                effect_id_field="refund_id", timeout_ms=1, read_back=lambda who: [],
            )  # fmt: skip
            with armor.run(task_id="ticket-9"):
                return tool(order_id="order-9")

        refund(self.agent)
        with self.assertRaises(WriteRefused) as refused:
            refund(self.scoped("org-1", "project-1", "ingest"))
        self.assertEqual((refused.exception.code, refunds), ("refuse_uncertain", ["order-9"]))

    def agent_with(self, tool: Any, **declared: Any) -> Any:
        """A process of its own with a Shield, and the service as its memory."""
        armor = Armor(
            "clerk", "1", mode="guard", organization="org-1", project="project-1", events=MemoryEvents(),
            actions=self.scoped("org-1", "project-1", "ingest"), store_timeout=10,
        )  # fmt: skip
        wrapped = armor.tool(tool, side_effect="write", identity_fields="order_id", timeout_ms=1, **declared)

        def call(order_id: str) -> Any:
            with armor.run(task_id="ticket-9"):
                return wrapped(order_id=order_id)

        return call

    def test_two_agents_follow_one_job_through_the_service(self) -> None:
        started, state = [], {"now": "running"}

        def start_export(order_id: str) -> dict[str, str]:
            started.append(order_id)
            return {"job_id": f"job-{len(started)}"}

        agents = [
            self.agent_with(start_export, job=Job("job_id", timeout_ms=60_000), job_status=lambda _: state["now"])
            for _ in range(2)
        ]
        first = agents[0]("order-9")
        self.assertEqual(agents[1]("order-9"), first)  # at work: the answer again, and no second job
        state["now"] = "succeeded"
        self.assertEqual(agents[1]("order-9"), first)
        self.assertEqual(started, ["order-9"])
        with psycopg.connect(self.admin_url) as connection:
            slots = connection.execute("SELECT state, job_id FROM plotarmor.action_slots WHERE tool = 'start_export'")
            self.assertEqual(slots.fetchall(), [("done", "job-1")])

    def test_a_total_tells_the_second_agent_that_the_write_happened(self) -> None:
        balance = {"now": 100}

        def refund(order_id: str) -> None:
            balance["now"] -= 1
            raise ToolTimeout("no answer")

        total = Total("balance", settle_ms=0, other_writers="none", step=-1)
        declared = {"total": total, "read_total": lambda _: FoundTotal(balance["now"])}
        with self.assertRaises(ToolTimeout):
            self.agent_with(refund, **declared)("order-9")
        with self.assertRaises(WriteRefused) as refused:
            self.agent_with(refund, **declared)("order-9")
        self.assertEqual((refused.exception.code, balance["now"]), ("refuse_done", 99))

    def test_a_person_settles_a_job_and_never_sees_its_answer(self) -> None:
        job = AcceptedJob("job-1", Payload.of({"iban": "secret"}))
        self.assertTrue(self.agent.finish(self.first, ActionState.ACCEPTED, NOW, job=job))
        self.assertTrue(self.agent.finish(self.stored(), ActionState.UNCERTAIN, NOW))
        (seen,) = self.person.find("org-1", "project-1", self.first.action_key)
        assert seen.job is not None
        self.assertEqual((seen.job.job_id, seen.job.answer.value), ("job-1", {}))
        place = ("org-1", "project-1", self.first.action_key, 1)
        settle(self.person, *place, happened=True, person="Ana", reason="in the dashboard", effect_id="r-1")
        self.assertEqual((self.stored().confirmed_by, self.stored().job), (ConfirmedBy.PERSON, job))

    def test_a_client_that_does_not_know_the_new_fields_works(self) -> None:
        """Exactly what the client sent before jobs and totals existed."""
        key = self.key(scopes=("ingest",))
        order = action("order-2")
        body = {"action": order.to_dict(), "attempt": attempt().to_dict(), "now_ms": NOW}
        self.assertFalse({"total", "read_at_ms"} & set(body["attempt"]))
        status, claim = self.call("POST", "/v1/actions:claim", key, body)
        self.assertEqual((status, claim["outcome"]), (200, "run"))
        self.assertNotIn("job", claim["record"])
        end = {
            "record": claim["record"], "state": "done", "now_ms": NOW, "settles_at_ms": None, "effect_id": "r-2",
            "extra_effect_ids": [], "result": None, "confirmed_by": "response", "settlement": None,
        }  # fmt: skip
        self.assertEqual(self.call("POST", "/v1/actions:finish", key, end), (200, {"finished": True}))

    def test_the_store_checks_a_person_without_the_service_too(self) -> None:
        from plotarmor.storage import PostgresActionStore

        with self.assertRaisesRegex(ContractError, "which person"):
            PostgresActionStore(self.pool).finish(
                self.first, ActionState.DONE, NOW, confirmed_by=ConfirmedBy.PERSON
            )
        for name, value in {"result": Payload.of(1), "settles_at_ms": 1, "extra_effect_ids": ("r-2",)}.items():
            with self.subTest(name), self.assertRaisesRegex(ContractError, name):
                PostgresActionStore(self.pool).finish(
                    self.first, ActionState.DONE, NOW, confirmed_by=ConfirmedBy.PERSON, settlement=self.DONE,
                    **{name: value},
                )  # fmt: skip
        self.assertEqual(self.stored(), self.first)

    def test_the_way_back_removes_the_keys_that_older_code_does_not_know(self) -> None:
        from plotarmor.storage import Database, migrate

        self.key(scopes=("settle",))
        admin = Database(self.admin_url, connections=2, statement_seconds=60)
        self.addCleanup(admin.close)
        self.assertEqual(migrate(admin, to=2)[-1], "back from 0003_settle_scope")
        self.addCleanup(migrate, admin)
        with psycopg.connect(self.admin_url) as connection:
            scopes = [row[0] for row in connection.execute("SELECT scopes FROM plotarmor.api_keys").fetchall()]
        self.assertIn(["ingest"], scopes)
        self.assertNotIn(["settle"], scopes)


if __name__ == "__main__":
    unittest.main()
