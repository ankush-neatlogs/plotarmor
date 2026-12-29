"""The API of the service through HTTP: keys and scopes, the one error shape, pages, limits, the runs
with their passports and receipts, and what the log may hold."""

from __future__ import annotations

import http.client
import json
import logging
import threading
import time
import unittest
from dataclasses import replace
from typing import Any
from unittest import mock

import psycopg

from plotarmor.client import EventSender, HttpActionStore
from plotarmor.interfaces import FoundEffect
from plotarmor.runtime import Armor
from plotarmor.schema import Passport
from plotarmor.service import create_app
from plotarmor.storage import StorageError, create_key, revoke_key
from tests.action_store import NOW, action, attempt
from tests.runtime_support import MemoryEvents
from tests.service_support import ServiceCase


def later(seconds: int = 120) -> Any:
    """The service, some time on: the runs have been quiet for long enough to be closed."""
    return mock.patch("plotarmor.service.runs._now_ms", lambda _: int((time.time() + seconds) * 1000))


class KeyTest(ServiceCase):
    def test_no_key_a_wrong_one_a_revoked_one_and_an_expired_one_get_the_same_answer(self) -> None:
        revoked, who = create_key(self.pool, "org-1", "project-1", ["read"])
        self.assertTrue(revoke_key(self.pool, "org-1", "project-1", who.key_id))
        self.assertFalse(revoke_key(self.pool, "org-1", "project-1", who.key_id))
        expired, old = create_key(self.pool, "org-1", "project-1", ["read"])
        with psycopg.connect(self.admin_url) as connection:
            connection.execute(
                "UPDATE plotarmor.api_keys SET expires_at = now() - interval '1 second' WHERE key_id = %s",
                (old.key_id,),
            )
        good = self.key()
        self.assertEqual(self.call("GET", "/v1/key", good)[0], 200)
        answers = [self.call("GET", "/v1/key", key) for key in (None, "pa_wrong", revoked, expired, good[:-1])]
        answers.append(self.call("GET", "/v1/key", Authorization=f"Basic {good}"))
        answers.append(self.call("GET", "/v1/key", Authorization=good))
        for answer in answers:
            self.assertEqual(answer, answers[0])
        self.assertEqual((answers[0][0], answers[0][1]["error"]["code"]), (401, "no_key"))

    def test_a_key_does_what_its_scopes_allow(self) -> None:
        reader = self.key(scopes=("read",))
        writer = self.key(scopes=("ingest",))
        self.assertEqual(
            self.call("GET", "/v1/key", reader)[1],
            {"org_id": "org-1", "project_id": "project-1", "key_id": mock.ANY, "label": "", "scopes": ["read"]},
        )
        claim = {"action": action().to_dict(), "attempt": attempt().to_dict(), "now_ms": NOW}
        refused = self.call("POST", "/v1/actions:claim", reader, claim)
        self.assertEqual((refused[0], refused[1]["error"]["code"]), (403, "not_permitted"))
        self.assertIn("lacks the scope `ingest`", refused[1]["error"]["message"])
        self.assertEqual(self.call("POST", "/v1/actions:claim", writer, claim)[0], 200)
        # The stored result of a write goes to the agents only. A key that reads does not get the slots.
        for path, body in (("/v1/actions:find", {"action_key": action().key}),):
            self.assertEqual(self.call("POST", path, reader, body)[0], 403)
        self.assertEqual(self.call("GET", "/v1/passports", writer)[0], 403)
        self.assertEqual(self.call("GET", "/v1/passports", reader)[0], 200)

    def test_a_key_is_stored_as_its_hash_and_needs_a_scope_that_exists(self) -> None:
        key = self.key()
        with psycopg.connect(self.admin_url) as connection:
            rows = connection.execute("SELECT * FROM plotarmor.api_keys").fetchall()
        self.assertTrue(rows)
        self.assertNotIn(key, repr(rows))
        self.assertNotIn(key.removeprefix("pa_"), repr(rows))
        for scopes in ([], ["root"], ["read", "everything"]):
            with self.assertRaisesRegex(ValueError, "at least one of the scopes"):
                create_key(self.pool, "org-1", "project-1", scopes)
        with self.assertRaisesRegex(ValueError, "the name of the person"):
            create_key(self.pool, "org-1", "project-1", ["settle"], " ")

    def test_health_needs_no_key_and_says_nothing_else(self) -> None:
        self.assertEqual(self.call("GET", "/healthz"), (200, {"status": "ok"}))
        for path in ("/docs", "/openapi.json", "/redoc", "/v1"):
            self.assertEqual(self.call("GET", path)[0], 404, path)


class ErrorTest(ServiceCase):
    def test_every_error_has_the_one_shape(self) -> None:
        key = self.key()
        claim = {"action": action().to_dict(), "attempt": attempt().to_dict(), "now_ms": NOW}
        cases: list[tuple[int, str, tuple[Any, ...]]] = [
            (401, "no_key", ("GET", "/v1/passports")),
            (404, "not_found", ("GET", "/v1/nothing", key)),
            (404, "not_found", ("GET", "/v1/runs/run-none/passport", key)),
            (405, "not_allowed", ("DELETE", "/v1/passports", key)),
            (400, "invalid", ("POST", "/v1/actions:claim", key, b"{not json")),
            (400, "invalid", ("POST", "/v1/actions:claim", key, [1, 2])),
            (400, "invalid", ("POST", "/v1/actions:claim", key, {**claim, "now_ms": -1})),
            (400, "invalid", ("POST", "/v1/actions:claim", key, {**claim, "more": 1})),
            (400, "invalid", ("POST", "/v1/actions:claim", key, {"action": claim["action"]})),
            (400, "invalid", ("POST", "/v1/actions:claim", key, {**claim, "attempt": {"run_id": 5}})),
            (400, "invalid", ("POST", "/v1/actions:finish", key, {"record": {}, "state": "over", "now_ms": 1})),
            (400, "invalid", ("GET", "/v1/passports?limit=many", key)),
            (400, "invalid", ("GET", "/v1/passports?limit=0", key)),
            (400, "invalid", ("GET", "/v1/passports?cursor=nonsense", key)),
            (400, "invalid", ("GET", "/v1/runs/run-1/events?cursor=YmVmb3JlLTE", key)),
            (413, "too_large", ("POST", "/v1/actions:claim", key, b" " * (2 * 1024 * 1024 + 1))),
        ]
        for status, code, request in cases:
            with self.subTest(request=request[:2], code=code):
                found, body = self.call(*request)
                self.assertEqual((found, body["error"]["code"]), (status, code), body)
                self.assertEqual(set(body) | {"error"}, {"error"})
                self.assertLessEqual({"code", "message"}, set(body["error"]))
                self.assertIsInstance(body["error"]["message"], str)

    def test_a_nul_character_is_the_mistake_of_the_client(self) -> None:
        key = self.key()
        for method, path, body in (
            ("GET", "/v1/runs/a%00b/passport", None),
            ("GET", "/v1/runs/a%00b/events", None),
            ("GET", "/v1/passports?agent_name=a%00b", None),
            ("POST", "/v1/actions:find", {"action_key": "a\0b"}),
        ):
            with self.subTest(path=path):
                status, answer = self.call(method, path, key, body)
                self.assertEqual((status, answer["error"]["code"]), (400, "invalid"))

    def test_an_invalid_record_says_where_and_is_not_stored(self) -> None:
        bad = {**action().to_dict(), "identity": {}}
        body = {"action": bad, "attempt": attempt().to_dict(), "now_ms": NOW}
        status, answer = self.call("POST", "/v1/actions:claim", self.key(), body)
        self.assertEqual(status, 400)
        self.assertEqual(answer["error"]["path"], "ExternalAction.identity")
        self.assertEqual(
            self.call("POST", "/v1/actions:find", self.key(), {"action_key": action().key})[1], {"records": []}
        )

    def test_a_database_that_fails_is_a_503_and_an_unknown_failure_a_500(self) -> None:
        key = self.key()
        self.assertEqual(self.call("GET", "/v1/key", key)[0], 200)
        store = "plotarmor.storage.records.PostgresRecordStore.list"
        with self.assertLogs("plotarmor.service", "ERROR"):
            with mock.patch(store, side_effect=StorageError("the database took too long to answer")):
                status, body = self.call("GET", "/v1/action-receipts", key)
        self.assertEqual((status, body["error"]["code"]), (503, "store_failed"))
        with self.assertLogs("plotarmor.service", "ERROR"):
            with mock.patch(store, side_effect=RuntimeError("anything")):
                status, body = self.call("GET", "/v1/action-receipts", key)
        self.assertEqual((status, body["error"]["code"]), (500, "failed"))

    def test_the_log_holds_no_key_and_nothing_that_was_sent(self) -> None:
        key, secret = self.key(), "card-4111-1111-1111-1111"
        seen: list[logging.LogRecord] = []
        handler = logging.Handler()
        handler.emit = seen.append  # type: ignore[method-assign]
        for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):  # those of the server do not go up
            logging.getLogger(name).addHandler(handler)
            self.addCleanup(logging.getLogger(name).removeHandler, handler)
        body = {
            "action": action(order=secret).to_dict(),
            "attempt": attempt(known_effect_ids=(secret,)).to_dict(),
            "now_ms": NOW,
        }
        store = "plotarmor.storage.actions.PostgresActionStore.claim"
        failures = (RuntimeError(f"cannot store {secret}"), StorageError("the database failed: connection lost"))
        for failure in failures:
            with mock.patch(store, side_effect=failure):
                self.assertGreaterEqual(self.call("POST", "/v1/actions:claim", key, body)[0], 500)
        self.assertEqual(self.call("POST", "/v1/actions:claim", key, {**body, "now_ms": secret})[0], 400)
        self.assertEqual(self.call("POST", f"/v1/runs/{secret}/events", key, {"events": [{"x": secret}]})[0], 400)
        self.assertEqual(self.call("GET", "/v1/passports", f"{key}x")[0], 401)
        self.assertEqual(len(seen), 2, [record.getMessage() for record in seen])
        logged = " ".join(f"{record.getMessage()} {record.exc_info} {record.args}" for record in seen)
        self.assertIn("POST /v1/actions:claim failed with RuntimeError", logged)
        self.assertNotIn(secret, logged)
        self.assertNotIn(key, logged)
        self.assertNotIn(key.removeprefix("pa_"), logged)

    def test_a_smaller_body_limit_can_be_set(self) -> None:
        self.url = self.serve(create_app(self.pool, max_body_bytes=200))
        key = self.key()
        self.assertEqual(self.call("POST", "/v1/actions:find", key, {"action_key": "a" * 64})[0], 200)
        status, body = self.call("POST", "/v1/actions:find", key, {"action_key": "a" * 200})
        self.assertEqual((status, body["error"]["code"]), (413, "too_large"))
        self.assertIn("larger than 200 bytes", body["error"]["message"])
        # A body that does not say how long it is gets the same answer, once that much has arrived.
        connection = http.client.HTTPConnection(self.url.removeprefix("http://"), timeout=30)
        self.addCleanup(connection.close)
        parts = (b'{"action_key": "', *(b"a" * 50 for _ in range(10)), b'"}')
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        connection.request("POST", "/v1/actions:find", body=iter(parts), headers=headers, encode_chunked=True)
        response = connection.getresponse()
        self.assertEqual((response.status, json.loads(response.read())["error"]["code"]), (413, "too_large"))


class RunTest(ServiceCase):
    def test_a_run_is_listed_while_it_goes_on_and_gets_its_final_passport_when_it_is_over(self) -> None:
        key = self.key()
        going = self.refund_run(end=False, task="ticket-2", order="order-2")
        ended = self.refund_run()
        status, page = self.call("GET", "/v1/passports", key)
        self.assertEqual((status, page["next_cursor"]), (200, None))
        self.assertEqual([(p["run_id"], p["final"]) for p in page["records"]], [(ended, False), (going, False)])
        self.assertEqual(self.call("GET", f"/v1/runs/{ended}/result", key)[0], 404)
        with later():
            listed = self.call("GET", "/v1/passports", key)[1]["records"]
            self.assertEqual([(p["run_id"], p["final"]) for p in listed], [(ended, True), (going, False)])
            status, passport = self.call("GET", f"/v1/runs/{ended}/passport", key)
            status, result = self.call("GET", f"/v1/runs/{ended}/result", key)
        found = Passport.from_dict(passport)
        events = self.call("GET", f"/v1/runs/{ended}/events?limit=200", key)[1]["records"]
        self.assertEqual((found.agent.name, found.last_seq, found.lost_events), ("refund-agent", len(events), 0))
        self.assertEqual(passport, listed[0])
        self.assertEqual((status, result["run_id"], result["verdict"]), (200, ended, found.verdict))
        checks = {finding["check"]: finding["status"] for finding in result["findings"]}
        self.assertEqual(checks["idempotency.no_duplicate_actions"], "met")
        self.assertEqual(checks["outcome.requested_effects"], "met")
        # No cost limit was given, so the cost check does not apply; missing claim types remain open.
        self.assertEqual(checks["economics.cost_per_success"], "not_applicable")
        self.assertEqual(checks["receipts.final_claims"], "not_assessed")
        with later(2 * 24 * 60 * 60):  # a run that never ends is closed after a day
            status, closed = self.call("GET", f"/v1/runs/{going}/passport", key)
        self.assertEqual((status, closed["final"], closed["ended_at_ms"]), (200, True, None))

    def test_a_partial_replay_stays_open_during_simultaneous_lists(self) -> None:
        key = self.key()
        client = self.client()
        local = MemoryEvents()
        first_post, release = threading.Event(), threading.Event()

        class GatedClient:
            def _send(self, method: str, path: str, body: bytes) -> Any:
                answer = client._send(method, path, body)
                if method == "POST" and path.endswith("/events") and not first_post.is_set():
                    first_post.set()
                    if not release.wait(10):
                        raise TimeoutError("the test did not release the first event batch")
                return answer

        sender = EventSender(local, GatedClient(), every=30)
        self.addCleanup(sender.close, 10)
        self.addCleanup(release.set)
        armor = Armor(
            "refund-agent", "1", mode="guard", organization="org-1", project="project-1",
            events=sender, actions=HttpActionStore(client), store_timeout=10,
        )  # fmt: skip
        refunds: list[dict[str, Any]] = []

        def create_refund(order_id: str, amount: int) -> dict[str, Any]:
            refund = {"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id, "amount": amount}
            refunds.append(refund)
            return dict(refund)

        def read_back(identity: Any) -> list[FoundEffect]:
            return [
                FoundEffect(refund["refund_id"], refund, dict(refund))
                for refund in refunds
                if refund["order_id"] == identity["order_id"]
            ]

        refund = armor.tool(
            create_refund, side_effect="irreversible", identity_fields="order_id", content_fields="amount",
            effect_id_field="refund_id", timeout_ms=1_000, read_back=read_back,
        )  # fmt: skip
        with armor.run(
            task_id="ticket-replay",
            requests=[{"tool": "create_refund", "fields": {"order_id": "order-1", "amount": 50}}],
        ) as run:
            for _ in range(5):
                run.message("界" * 80_000)
            refund(order_id="order-1", amount=50)
            run.final("I refunded 50.")
            run.read_effects()
        run_id = str(run.id)
        shift = 25 * 60 * 60 * 1000
        local.events[:] = [
            replace(event, at_ms=None if event.at_ms is None else event.at_ms - shift)
            for event in local.events
        ]

        flushed: list[bool] = []
        delivery = threading.Thread(target=lambda: flushed.append(sender.flush(10)))
        delivery.start()
        self.assertTrue(first_post.wait(10))

        listed: list[tuple[int, Any]] = []
        gate = threading.Barrier(3)

        def list_passports() -> None:
            gate.wait()
            listed.append(self.call("GET", "/v1/passports", key))

        requests = [threading.Thread(target=list_passports) for _ in range(2)]
        for request in requests:
            request.start()
        gate.wait()
        for request in requests:
            request.join(10)
        self.assertEqual([status for status, _ in listed], [200, 200])
        self.assertEqual(
            [[item["run_id"] for item in page["records"]] for _, page in listed], [[run_id], [run_id]],
        )
        self.assertTrue(all(not page["records"][0]["final"] for _, page in listed))
        status, before = self.call("GET", f"/v1/runs/{run_id}/passport", key)
        self.assertEqual((status, before["final"], before["last_seq"]), (200, False, 1))

        release.set()
        delivery.join(10)
        self.assertEqual(flushed, [True])
        self.assertTrue(sender.close())
        status, after = self.call("GET", f"/v1/runs/{run_id}/passport", key)
        self.assertEqual((status, after["final"], after["last_seq"]), (200, True, len(local.events)))
        status, receipts = self.call("GET", f"/v1/action-receipts?run_id={run_id}", key)
        self.assertEqual((status, len(receipts["records"])), (200, 1))
        status, result = self.call("GET", f"/v1/runs/{run_id}/result", key)
        checks = {finding["check"]: finding["status"] for finding in result["findings"]}
        self.assertEqual((status, checks["outcome.requested_effects"]), (200, "met"))

    def test_a_failed_receipt_insert_rolls_back_the_passport_and_result(self) -> None:
        run, key = self.refund_run(), self.key()
        with psycopg.connect(self.admin_url, autocommit=True) as db, later():
            db.execute("ALTER TABLE plotarmor.records ADD CONSTRAINT stop_receipts CHECK (kind <> 'ActionReceipt')")
            try:
                status, _ = self.call("GET", f"/v1/runs/{run}/passport", key)
                self.assertEqual(status, 500)
                rows = db.execute("SELECT kind, final FROM plotarmor.records WHERE run_id = %s", (run,))
                self.assertEqual(rows.fetchall(), [("Passport", False)])
            finally:
                db.execute("ALTER TABLE plotarmor.records DROP CONSTRAINT stop_receipts")
            status, found = self.call("GET", f"/v1/runs/{run}/passport", key)
            self.assertEqual((status, found["final"]), (200, True))
            self.assertEqual(self.call("GET", f"/v1/runs/{run}/result", key)[0], 200)
            cited = [id for section in found["sections"] for id in section["receipt_ids"]]
            self.assertEqual(len(cited), 1)
            page = self.call("GET", f"/v1/action-receipts?run_id={run}", key)[1]
            self.assertEqual([r["receipt_id"] for r in page["records"]], cited)

    def test_an_existing_passport_with_a_missing_receipt_fails_closed(self) -> None:
        run, key = self.refund_run(), self.key()
        with later():
            self.assertTrue(self.call("GET", f"/v1/runs/{run}/passport", key)[1]["final"])
        with psycopg.connect(self.admin_url) as db:
            removed = db.execute("DELETE FROM plotarmor.records WHERE kind = 'ActionReceipt' AND run_id = %s", (run,))
            self.assertEqual(removed.rowcount, 1)
        for path in ("/v1/passports", f"/v1/runs/{run}/passport", f"/v1/runs/{run}/result"):
            self.assertEqual(self.call("GET", path, key)[0], 503)

    def test_the_receipt_of_a_write_names_its_evidence_and_holds_no_result(self) -> None:
        key = self.key()
        run = self.refund_run()
        with later():
            self.call("GET", f"/v1/runs/{run}/passport", key)
        status, page = self.call("GET", f"/v1/action-receipts?run_id={run}", key)
        self.assertEqual((status, len(page["records"]), page["next_cursor"]), (200, 1, None))
        receipt = page["records"][0]
        self.assertEqual((receipt["state"], receipt["effect_id"], receipt["slot"]), ("done", "refund-1", 1))
        self.assertEqual(receipt["action"]["identity"], {"order_id": "order-1"})
        self.assertNotIn("result", receipt)
        events = {e["seq"]: e for e in self.call("GET", f"/v1/runs/{run}/events?limit=200", key)[1]["records"]}
        for ref in receipt["evidence"]:
            self.assertEqual((ref["run_id"], ref["record_type"]), (run, "event"))
            self.assertIn(int(ref["record_id"]), events)
        self.assertEqual(self.call("GET", "/v1/action-receipts?run_id=run-none", key)[1]["records"], [])
        self.assertEqual(self.call("GET", f"/v1/runs/{run}/receipts", key), (200, {"records": [], "next_cursor": None}))

    def test_action_receipts_are_visible_only_to_the_right_project_and_scope(self) -> None:
        run = self.refund_run()
        good = self.key()
        with later():
            self.assertTrue(self.call("GET", f"/v1/runs/{run}/passport", good)[1]["final"])
        listed = self.call("GET", "/v1/action-receipts", good)[1]["records"]
        self.assertEqual(len(listed), 1)
        receipt_id = listed[0]["receipt_id"]
        paths = (
            "/v1/action-receipts",
            f"/v1/action-receipts?receipt_id={receipt_id}",
            f"/v1/action-receipts?run_id={run}",
        )
        for path in paths:
            with self.subTest(path=path):
                status, page = self.call("GET", path, good)
                self.assertEqual(status, 200)
                self.assertEqual([item["receipt_id"] for item in page["records"]], [receipt_id])

        revoked, revoked_who = create_key(self.pool, "org-1", "project-1", ["read"])
        self.assertTrue(revoke_key(self.pool, "org-1", "project-1", revoked_who.key_id))
        for key in (None, "pa_wrong", revoked):
            for path in paths:
                with self.subTest(key=key, path=path):
                    status, body = self.call("GET", path, key)
                    self.assertEqual((status, body["error"]["code"]), (401, "no_key"))
                    self.assertNotIn(receipt_id, str(body))

        for key in (self.key("org-2"), self.key("org-1", "project-2")):
            for path in paths:
                with self.subTest(key=key, path=path):
                    self.assertEqual(
                        self.call("GET", path, key),
                        (200, {"records": [], "next_cursor": None}),
                    )

        writer = self.key(scopes=("ingest",))
        for path in paths:
            with self.subTest(key="writer", path=path):
                status, body = self.call("GET", path, writer)
                self.assertEqual((status, body["error"]["code"]), (403, "not_permitted"))
                self.assertNotIn(receipt_id, str(body))

        for path in (
            "/v1/action-receipts?receipt_id=receipt-guessed",
            "/v1/action-receipts?run_id=run-guessed",
        ):
            self.assertEqual(self.call("GET", path, good), (200, {"records": [], "next_cursor": None}))

        foreign = [
            self.refund_run("org-2", "project-1", task="ticket-2", order="order-2"),
            self.refund_run("org-2", "project-1", task="ticket-3", order="order-3"),
        ]
        foreign_key = self.key("org-2", "project-1")
        with later():
            for foreign_run in foreign:
                self.assertTrue(self.call("GET", f"/v1/runs/{foreign_run}/passport", foreign_key)[1]["final"])
        foreign_ids = {
            item["receipt_id"]
            for foreign_run in foreign
            for item in self.call("GET", f"/v1/action-receipts?run_id={foreign_run}", foreign_key)[1]["records"]
        }
        cursor = self.call("GET", "/v1/action-receipts?limit=1", foreign_key)[1]["next_cursor"]
        self.assertIsNotNone(cursor)
        status, page = self.call("GET", f"/v1/action-receipts?cursor={cursor}", good)
        self.assertEqual(status, 200)
        self.assertTrue(foreign_ids.isdisjoint(item["receipt_id"] for item in page["records"]))

    def test_a_list_can_close_a_run_behind_a_full_page_of_active_runs(self) -> None:
        from tests.certificate_support import context, ended, events

        key = self.key()
        for i in range(21):
            run_id = f"run-{i}"
            start = context(run_id, org_id="org-1", project_id="project-1")
            batch = events(start, ended(), at=int(time.time() * 1000))
            body = {"events": [e.to_dict() for e in (batch if i == 0 else batch[:1])]}
            self.assertEqual(self.call("POST", f"/v1/runs/{run_id}/events", key, body)[0], 200)
        with later():
            status, page = self.call("GET", "/v1/passports?final=true&limit=1", key)
        self.assertEqual((status, [p["run_id"] for p in page["records"]]), (200, ["run-0"]))

    def test_passports_are_listed_by_agent_version_plane_and_state(self) -> None:
        key = self.key()
        first = self.refund_run(agent="refund-agent", version="1", plane="build", task="t-1")
        second = self.refund_run(agent="refund-agent", version="2", plane="production", task="t-2")
        third = self.refund_run(agent="mail-agent", version="1", plane="production", task="t-3", end=False)
        with later():
            cases = {
                "": [third, second, first],
                "agent.name=refund-agent": [second, first],
                "agent.name=refund-agent&agent.version=2": [second],
                "agent.version=1": [third, first],
                "plane=production": [third, second],
                "plane=build&agent.name=mail-agent": [],
                "final=true": [second, first],
                "final=false": [third],
                "final=true&plane=production&agent.name=refund-agent&agent.version=2": [second],
                "agent.name=refund": [],
                "no.such.field=1": [],
            }
            for query, runs in cases.items():
                with self.subTest(query):
                    status, page = self.call("GET", f"/v1/passports?{query}", key)
                    self.assertEqual((status, [p["run_id"] for p in page["records"]]), (200, runs))

    def test_pages_have_at_most_200_records_and_a_cursor_to_the_next(self) -> None:
        key = self.key()
        runs = [self.refund_run(task=f"t-{number}", end=False) for number in range(5)]
        seen, cursor = [], ""
        for size in (2, 2, 1):
            status, page = self.call("GET", f"/v1/passports?limit=2{cursor}", key)
            self.assertEqual((status, len(page["records"])), (200, size))
            self.assertEqual(set(page), {"records", "next_cursor"})
            seen += [passport["run_id"] for passport in page["records"]]
            cursor = f"&cursor={page['next_cursor']}"
        self.assertEqual((seen, page["next_cursor"]), (runs[::-1], None))
        status, page = self.call("GET", "/v1/passports?limit=100000", key)
        self.assertEqual((status, len(page["records"])), (200, 5))
        # The events of a run, in order.
        seqs, cursor = [], ""
        while cursor is not None:
            status, page = self.call("GET", f"/v1/runs/{runs[0]}/events?limit=3{cursor}", key)
            self.assertLessEqual(len(page["records"]), 3)
            seqs += [event["seq"] for event in page["records"]]
            cursor = page["next_cursor"] and f"&cursor={page['next_cursor']}"
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        self.assertGreater(len(seqs), 3)

    def test_no_page_is_longer_than_200(self) -> None:
        events = self.call("GET", f"/v1/runs/{self.refund_run()}/events", self.key())[1]["records"]
        first, tool_call = events[0], next(event for event in events if "arguments" in event["body"])
        many = [first] + [{**tool_call, "seq": seq} for seq in range(2, 252)]
        run = first["run_id"]
        self.empty()
        self.assertEqual(self.call("POST", f"/v1/runs/{run}/events", self.key(), {"events": many})[1], {"stored": 251})
        status, page = self.call("GET", f"/v1/runs/{run}/events?limit=1000", self.key())
        self.assertEqual((status, len(page["records"])), (200, 200))
        status, rest = self.call("GET", f"/v1/runs/{run}/events?limit=1000&cursor={page['next_cursor']}", self.key())
        self.assertEqual(
            ([event["seq"] for event in rest["records"]], rest["next_cursor"]), (list(range(201, 252)), None)
        )


class EventTest(ServiceCase):
    def setUp(self) -> None:
        super().setUp()
        self.token = self.key()
        self.events = self.call("GET", f"/v1/runs/{self.refund_run()}/events", self.token)[1]["records"]
        self.path = f"/v1/runs/{self.events[0]['run_id']}/events"
        self.empty()

    def stored(self) -> list[int]:
        status, page = self.call("GET", f"{self.path}?limit=200", self.token)
        return [event["seq"] for event in page["records"]] if status == 200 else []

    def test_an_event_that_is_sent_again_is_stored_once(self) -> None:
        send = lambda events: self.call("POST", self.path, self.token, {"events": events})  # noqa: E731
        self.assertEqual(send(self.events[:4]), (200, {"stored": 4}))
        self.assertEqual(send(self.events[:4]), (200, {"stored": 0}))
        self.assertEqual(send(self.events[2:]), (200, {"stored": len(self.events) - 4}))
        self.assertEqual(self.stored(), list(range(1, len(self.events) + 1)))
        status, page = self.call("GET", f"{self.path}?limit=200", self.token)
        self.assertEqual(page["records"], self.events)

    def test_another_event_under_a_stored_number_is_a_conflict_and_nothing_of_its_batch_is_stored(self) -> None:
        self.call("POST", self.path, self.token, {"events": self.events[:3]})
        other = {**self.events[3], "seq": 3}
        status, body = self.call("POST", self.path, self.token, {"events": [other, *self.events[3:]]})
        self.assertEqual((status, body["error"]["code"]), (409, "conflict"))
        self.assertIn("already has another event 3", body["error"]["message"])
        self.assertEqual(self.stored(), [1, 2, 3])

    def test_a_batch_is_of_one_run_and_not_too_long(self) -> None:
        elsewhere = "/v1/runs/run-other/events"
        status, body = self.call("POST", elsewhere, self.token, {"events": self.events[:2]})
        self.assertEqual((status, body["error"]["code"]), (400, "invalid"))
        twice = {"events": [self.events[1], self.events[1]]}
        self.assertEqual(self.call("POST", self.path, self.token, twice)[0], 400)
        too_many = {"events": [{}] * 1001}
        status, body = self.call("POST", self.path, self.token, too_many)
        self.assertEqual((status, body["error"]["code"]), (413, "too_large"))
        self.assertEqual(self.call("POST", self.path, self.token, {"events": [{"seq": 1}]})[0], 400)
        self.assertEqual(self.stored(), [])

    def test_a_run_id_may_hold_any_character(self) -> None:
        run_id = "ticket/7 é?#"
        first = {**self.events[0], "run_id": run_id}
        first["body"] = {**first["body"], "context": {**first["body"]["context"], "run_id": run_id}}
        path = "/v1/runs/ticket%2F7%20%C3%A9%3F%23"
        self.assertEqual(self.call("POST", f"{path}/events", self.token, {"events": [first]}), (200, {"stored": 1}))
        self.assertEqual(self.call("GET", f"{path}/events", self.token)[1]["records"], [first])
        self.assertEqual(self.call("GET", f"{path}/passport", self.token)[1]["run_id"], run_id)


if __name__ == "__main__":
    unittest.main()
