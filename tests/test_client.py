"""The client of the service: how long an agent waits for it, what happens when it is down, and the
sender of events. The servers here are small fakes on a free port of this machine, so nothing needs
Postgres."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import patch

from plotarmor.client import Client, EventSender, HttpActionStore, ServiceError
from plotarmor.client.events import BATCH_BYTES
from plotarmor.contract import ContractError
from plotarmor.interfaces import Conflict, WriteRefused
from plotarmor.runtime import Armor
from plotarmor.schema import ActionState
from tests.action_store import NOW, MemoryActionStore, action, attempt
from tests.certificate_support import good_run
from tests.runtime_support import MemoryEvents

KEY = "pa_a-key-for-the-tests"


class FakeService:
    """Answers as the service does, from a MemoryActionStore and a dict of events. `down` makes every
    request fail with a 503, and `hang` makes it wait until the test lets go."""

    def __init__(self) -> None:
        self.actions = MemoryActionStore()
        self.events: dict[str, dict[int, Any]] = {}
        self.requests: list[tuple[str, str]] = []
        self.batches: list[int] = []
        self.completes: list[bool] = []
        self.sizes: list[int] = []
        self.max_body = 2 * 1024 * 1024
        self.down = False
        self.hang: threading.Event | None = None
        self.refuse: tuple[int, str, str] | None = None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_: Any) -> None:
                pass

            def do_GET(self) -> None:
                self.answer(None)

            def do_POST(self) -> None:
                data = self.rfile.read(int(self.headers["Content-Length"]))
                fake.sizes.append(len(data))
                self.answer(json.loads(data))

            def answer(self, body: Any) -> None:
                fake.requests.append((self.command, self.path))
                if fake.hang is not None:
                    fake.hang.wait(30)
                status, answer = fake.handle(self.headers.get("Authorization"), self.path, body)
                text = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(text)))
                self.end_headers()
                self.wfile.write(text)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        if self.hang is not None:
            self.hang.set()
        self.server.shutdown()
        self.server.server_close()

    def handle(self, authorization: str | None, path: str, body: Any) -> tuple[int, Any]:
        if authorization != f"Bearer {KEY}":
            return 401, {"error": {"code": "no_key", "message": "The service needs a key."}}
        if self.down:
            return 503, {"error": {"code": "store_failed", "message": "The service cannot reach its database."}}
        if self.refuse is not None:
            status, code, message = self.refuse
            return status, {"error": {"code": code, "message": message, "path": "events", "problem": message}}
        if path == "/v1/key":
            return 200, {"org_id": "org-1", "project_id": "project-1", "key_id": "key-1", "scopes": ["ingest"]}
        if path == "/v1/actions:claim":
            from plotarmor.schema import Attempt, ExternalAction

            claim = self.actions.claim(
                ExternalAction.from_dict(body["action"]), Attempt.from_dict(body["attempt"]), body["now_ms"]
            )
            return 200, claim.to_dict()
        if path == "/v1/actions:finish":
            from plotarmor.schema import ActionRecord, ConfirmedBy, Payload

            by = body.get("confirmed_by") and ConfirmedBy(body["confirmed_by"])
            result = body.get("result") and Payload.from_dict(body["result"])
            finished = self.actions.finish(
                ActionRecord.from_dict(body["record"]), ActionState(body["state"]), body["now_ms"],
                settles_at_ms=body.get("settles_at_ms"), effect_id=body.get("effect_id"), result=result,
                confirmed_by=by,
            )  # fmt: skip
            return 200, {"finished": finished}
        if path.startswith("/v1/runs/") and path.endswith("/events"):
            if self.sizes[-1] > self.max_body:
                return 413, {"error": {"code": "too_large", "message": "Send less at once."}}
            stored = self.events.setdefault(path.split("/")[3], {})
            self.batches.append(len(body["events"]))
            self.completes.append(bool(body.get("complete")))
            for event in body["events"]:
                stored[event["seq"]] = event
            return 200, {"stored": len(body["events"])}
        return 404, {"error": {"code": "not_found", "message": "There is no such address."}}


class ClientCase(unittest.TestCase):
    def setUp(self) -> None:
        self.service = FakeService()
        self.addCleanup(self.service.close)

    def client(self, **settings: Any) -> Client:
        client = Client(self.service.url, KEY, **settings)
        self.addCleanup(client.close)
        return client

    def agent(self, client: Client, **declared: Any) -> tuple[Armor, Any, list[str]]:
        """An agent in guard mode with the service as its memory, and the orders that its tool refunded."""
        made: list[str] = []
        armor = Armor(
            "refund-agent", "1", mode="guard", organization="org-1", project="project-1",
            events=MemoryEvents(), actions=HttpActionStore(client), store_timeout=declared.pop("store_timeout", 2.0),
        )  # fmt: skip

        def create_refund(order_id: str, amount: int) -> dict[str, Any]:
            made.append(order_id)
            return {"refund_id": f"refund-{len(made)}", "order_id": order_id, "amount": amount}

        refund = armor.tool(
            create_refund, side_effect="irreversible", identity_fields="order_id", content_fields="amount",
            effect_id_field="refund_id", timeout_ms=1_000, **declared,
        )  # fmt: skip
        return armor, refund, made


class ClientTest(ClientCase):
    def test_the_address_and_the_key_are_checked_and_the_key_is_never_shown(self) -> None:
        for url in ("127.0.0.1:8080", "ftp://example.test", "http://"):
            with self.assertRaisesRegex(ValueError, "must start with http:// or https://"):
                Client(url, KEY)
        for key in ("", " pa_x", "pa_x\n", "pa_é"):
            with self.assertRaisesRegex(ValueError, "the key of the service is empty or holds characters"):
                Client(self.service.url, key)
        client = self.client()
        self.assertEqual(repr(client), f"Client('{self.service.url}')")
        self.service.down = True
        with self.assertRaises(ServiceError) as failed:
            client.get("/v1/key")
        self.assertNotIn(KEY, f"{failed.exception} {failed.exception!r} {vars(failed.exception)}")

    def test_the_organization_and_the_project_come_from_the_key(self) -> None:
        client = self.client()
        self.assertEqual((client.org_id, client.project_id, client.org_id), ("org-1", "project-1", "org-1"))
        self.assertEqual(self.service.requests, [("GET", "/v1/key")])
        other = Client(self.service.url, "pa_not-the-key")
        self.addCleanup(other.close)
        with self.assertRaises(ServiceError) as refused:
            other.org_id
        self.assertEqual((refused.exception.status, refused.exception.code), (401, "no_key"))

    def test_an_error_of_the_service_is_the_error_that_a_local_store_raises(self) -> None:
        client = self.client()
        cases: list[tuple[tuple[int, str, str], type[Exception]]] = [
            ((400, "invalid", "is missing"), ContractError),
            ((409, "ended", "the write has ended: it is done"), ValueError),
            ((409, "conflict", "run 'run-1' already has another event 3"), Conflict),
            ((403, "wrong_project", "This key is for another project."), ServiceError),
            ((500, "failed", "The service failed."), ServiceError),
        ]
        for refusal, kind in cases:
            self.service.refuse = refusal
            with self.assertRaises(kind) as raised:
                client.post("/v1/actions:find", {"action_key": "a"})
            self.assertIs(type(raised.exception), kind)
            self.assertIn(refusal[2], str(raised.exception))

    def test_a_service_that_does_not_answer_costs_one_timeout(self) -> None:
        self.service.hang = threading.Event()
        store = HttpActionStore(self.client(timeout=0.2))
        started = time.monotonic()
        with self.assertRaisesRegex(ServiceError, "cannot be reached: did not answer in time"):
            store.claim(action(), attempt(), NOW)
        self.assertLess(time.monotonic() - started, 5)  # 0.2 seconds, with room for a busy machine

    def test_a_service_that_is_not_there_is_an_error_at_once(self) -> None:
        listener = socket.create_server(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.close()  # nothing listens on a port that was just free
        store = HttpActionStore(Client(f"http://127.0.0.1:{port}", KEY, timeout=30))
        started = time.monotonic()
        with self.assertRaisesRegex(ServiceError, "cannot be reached: ConnectionRefusedError"):
            store.claim(action(), attempt(), NOW)
        self.assertLess(time.monotonic() - started, 10)

    def test_a_kept_connection_that_the_service_closed_is_opened_again(self) -> None:
        """A server closes a connection that was idle for a while. The next call must not fail for it."""
        client = self.client()
        store = HttpActionStore(client)
        first = store.claim(action(), attempt(), NOW)
        client._local.connection.sock.shutdown(socket.SHUT_RDWR)  # as if the other end had closed it
        self.assertEqual(store.claim(action(), attempt("call-2"), NOW).outcome.value, "wait")
        self.assertTrue(store.finish(first.record, ActionState.FAILED, NOW))

    def test_each_thread_has_its_own_connection_and_close_ends_them_all(self) -> None:
        client = self.client()
        threads = [threading.Thread(target=client.get, args=("/v1/key",)) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(client._open), 4)
        client.close()
        self.assertEqual(client._open, [])
        self.assertEqual(client.get("/v1/key")["org_id"], "org-1")


class GuardOverHttpTest(ClientCase):
    def test_one_refund_for_a_repeated_call(self) -> None:
        armor, refund, made = self.agent(self.client())
        with armor.run(task_id="ticket-1"):
            first = refund(order_id="order-1", amount=50)
            self.assertEqual(refund(order_id="order-1", amount=50), first)
            with self.assertRaises(WriteRefused) as conflict:
                refund(order_id="order-1", amount=40)
        self.assertEqual((made, conflict.exception.code), (["order-1"], "refuse_conflict"))

    def test_a_service_that_is_down_refuses_the_write_unless_the_tool_allows_it(self) -> None:
        self.service.down = True
        with self.assertLogs("plotarmor.shield", logging.WARNING):
            armor, refund, made = self.agent(self.client())
            with armor.run(task_id="ticket-1"):
                with self.assertRaises(WriteRefused) as refused:
                    refund(order_id="order-1", amount=50)
            self.assertEqual((made, refused.exception.code), ([], "shield_failed"))
            armor, refund, made = self.agent(self.client(), on_shield_failure="allow")
            with armor.run(task_id="ticket-2"):
                self.assertEqual(refund(order_id="order-2", amount=50)["refund_id"], "refund-1")
            self.assertEqual(made, ["order-2"])

    def test_the_agent_waits_for_the_service_no_longer_than_the_store_timeout(self) -> None:
        """The service takes the request and never answers. The client would wait for 30 seconds."""
        self.service.hang = threading.Event()
        with self.assertLogs("plotarmor.shield", logging.WARNING):
            for failure, ran in (("refuse", []), ("allow", ["order-1"])):
                armor, refund, made = self.agent(self.client(timeout=30), on_shield_failure=failure, store_timeout=0.3)
                started = time.monotonic()
                with armor.run(task_id=f"ticket-{failure}"):
                    try:
                        refund(order_id="order-1", amount=50)
                    except WriteRefused as refused:
                        self.assertEqual(refused.code, "shield_failed")
                # Two calls to the store at most, 0.3 seconds each: far from the 30 of the client.
                self.assertLess(time.monotonic() - started, 10)
                self.assertEqual(made, ran)


class EventSenderTest(ClientCase):
    def setUp(self) -> None:
        super().setUp()
        self.local = MemoryEvents()

    def sender(self, **settings: Any) -> EventSender:
        sender = EventSender(self.local, self.client(), **{"every": 0.05, **settings})
        self.addCleanup(sender.close, 0.1)
        return sender

    def run_agent(self, sender: EventSender, calls: int = 3) -> str:
        armor = Armor("agent", "1", organization="org-1", project="project-1", events=sender)
        read = armor.tool(lambda order_id: {"order_id": order_id}, name="get_order", side_effect="read")
        with armor.run() as run:
            for number in range(calls):
                read(f"order-{number}")
        return str(run.id)

    def sent(self, run_id: str) -> list[Any]:
        return [event for _, event in sorted(self.service.events.get(run_id, {}).items())]

    def test_close_wins_a_racing_append_without_sending_after_close(self) -> None:
        class GatedEvents(MemoryEvents):
            def __init__(self) -> None:
                super().__init__()
                self.entered, self.release = threading.Event(), threading.Event()
                self.gate = True

            def append(self, event: Any) -> None:
                if self.gate:
                    self.gate = False
                    self.entered.set()
                    if not self.release.wait(10):
                        raise TimeoutError("the test did not release the local event store")
                super().append(event)

        local = GatedEvents()
        sender = EventSender(local, self.client(), every=0.01)
        racing = threading.Thread(target=lambda: sender.append(good_run()[0]))
        racing.start()
        self.assertTrue(local.entered.wait(10))
        closed: list[bool] = []
        closing = threading.Thread(target=lambda: closed.append(sender.close(10)))
        closing.start()
        closing.join(10)
        self.assertEqual(closed, [True])
        local.release.set()
        racing.join(10)
        self.assertFalse(racing.is_alive())
        self.assertEqual(self.service.requests, [])

    def test_the_events_of_a_run_arrive_in_order_and_the_agent_reads_its_own_as_before(self) -> None:
        sender = self.sender()
        run_id = self.run_agent(sender)
        self.assertTrue(sender.flush())
        local = [event.to_dict() for event in sender.read("org-1", "project-1", run_id)]
        self.assertEqual(self.sent(run_id), local)
        self.assertEqual((len(local), sender.unsent_runs, sender.lost), (8, 0, 0))

    def test_events_leave_in_batches_and_not_one_by_one(self) -> None:
        sender = self.sender(every=30)  # nothing leaves by itself during the run
        run_id = self.run_agent(sender, calls=150)
        self.assertEqual(self.service.batches, [])
        self.assertTrue(sender.flush())
        self.assertEqual(self.service.batches, [200, 102])
        self.assertEqual([event["seq"] for event in self.sent(run_id)], list(range(1, 303)))

    def test_close_marks_only_the_final_ingest_batch_complete(self) -> None:
        sender = self.sender(every=30)
        run_id = self.run_agent(sender, calls=150)
        self.assertTrue(sender.close())
        self.assertEqual(self.service.batches, [200, 102])
        self.assertEqual(self.service.completes, [False, True])
        self.assertEqual([event["seq"] for event in self.sent(run_id)], list(range(1, 303)))

    def test_run_ended_is_not_the_ingest_boundary(self) -> None:
        sender = self.sender(every=30)
        armor = Armor("agent", "1", organization="org-1", project="project-1", events=sender)
        read = armor.tool(lambda order_id: {"order_id": order_id}, name="get_order", side_effect="read")
        run = armor.run()
        run.start()
        for number in range(150):
            read(f"order-{number}")
        run.end()
        run.read_effects()
        self.assertTrue(sender.close())
        stored = self.sent(str(run.id))
        kinds = [event["body"]["kind"] for event in stored]
        self.assertLess(kinds.index("run_ended"), kinds.index("effects_read"))
        self.assertTrue(self.service.completes[-1])
        self.assertTrue(all(not complete for complete in self.service.completes[:-1]))
        self.assertEqual([event["seq"] for event in stored], list(range(1, len(stored) + 1)))

    def test_unicode_batches_fit_the_byte_limit_including_the_envelope(self) -> None:
        sender = self.sender(every=30)
        armor = Armor("agent", "1", organization="org-1", project="project-1", events=sender)
        with armor.run() as run:
            for _ in range(9):
                run.message("界" * 80_000)
        self.assertTrue(sender.close())
        self.assertLessEqual(max(self.service.sizes), BATCH_BYTES)
        self.assertEqual((sender.lost, len(self.sent(run.id))), (0, 11))
        self.assertEqual(self.sent(run.id), [event.to_dict() for event in sender.read("org-1", "project-1", run.id)])

    def test_a_success_status_without_an_event_acknowledgment_is_not_delivery(self) -> None:
        handle = self.service.handle

        def forget_first_batch(*args: Any) -> tuple[int, Any]:
            return (200, {}) if len(self.service.requests) == 1 else handle(*args)

        with patch.object(self.service, "handle", forget_first_batch), self.assertLogs("plotarmor", logging.WARNING):
            sender = self.sender()
            run_id = self.run_agent(sender)
            self.assertTrue(sender.close())
        self.assertEqual((len(self.sent(run_id)), sender.unsent_runs), (8, 0))

    def test_an_oversize_event_does_not_lose_its_neighbors_or_look_sent(self) -> None:
        self.service.max_body = 2_000
        sender = self.sender(every=30)
        armor = Armor("agent", "1", organization="org-1", project="project-1", events=sender)
        with armor.run() as run:
            run.message("x" * 3_000)
            run.message("small")
        with self.assertLogs("plotarmor", logging.WARNING):
            self.assertFalse(sender.close())
        self.assertEqual(sender.lost, 1)
        self.assertEqual([event["seq"] for event in self.sent(run.id)], [1, 3, 4])
        self.assertEqual(len(sender.read("org-1", "project-1", run.id)), 4)

    def test_a_call_does_not_wait_for_a_service_that_hangs(self) -> None:
        self.service.hang = threading.Event()
        sender = self.sender()
        started = time.monotonic()
        run_id = self.run_agent(sender)
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(sender.flush(0.2))
        self.assertEqual((self.sent(run_id), sender.unsent_runs), ([], 1))
        self.service.hang.set()
        self.assertTrue(sender.flush())
        self.assertEqual(len(self.sent(run_id)), 8)

    def test_what_was_recorded_while_the_service_was_down_arrives_later(self) -> None:
        self.service.down = True
        with self.assertLogs("plotarmor", logging.WARNING) as logged:
            sender = self.sender()
            first = self.run_agent(sender)
            self.assertFalse(sender.flush(0.3))
            second = self.run_agent(sender)
            self.service.down = False
            self.assertTrue(sender.flush())
        self.assertEqual((len(self.sent(first)), len(self.sent(second)), sender.lost), (8, 8, 0))
        self.assertEqual(len(logged.records), 1, "it says once that it cannot send, and not for each try")

    def test_a_batch_that_the_service_refuses_is_counted_and_the_rest_goes_on(self) -> None:
        self.service.refuse = (400, "invalid", "has an event that cannot be read")
        with self.assertLogs("plotarmor", logging.WARNING) as logged:
            sender = self.sender()
            refused = self.run_agent(sender)
            self.assertFalse(sender.flush())
            self.assertEqual(sender.unsent_runs, 0)
        self.assertEqual((sender.lost, self.sent(refused)), (8, []))
        self.assertNotIn("order-1", logged.output[0])
        self.service.refuse = None
        accepted = self.run_agent(sender)
        self.assertFalse(sender.close())
        self.assertEqual((len(self.sent(accepted)), sender.lost), (8, 8))

    def test_a_run_of_an_earlier_process_can_be_sent_again(self) -> None:
        run_id = self.run_agent(self.sender(every=30))  # this sender ends before it sends anything
        later = self.sender()
        later.send_run("org-1", "project-1", run_id)
        self.assertTrue(later.flush())
        self.assertEqual(len(self.sent(run_id)), 8)
        self.assertTrue(later.close())


if __name__ == "__main__":
    unittest.main()
