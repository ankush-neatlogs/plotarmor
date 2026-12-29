"""PASS-015: a run in production, from its recorded events to its passport, through the public API only.

The events are two recordings in tests/passports, so every check here can be done again from the same
evidence: one run that PlotArmor guarded, and one where it only watched and the refund was made twice.
What the service says is computed a second time in this process, from the events that the service gives
back, and must be the same.
"""

from __future__ import annotations

import time
import unittest
from dataclasses import replace
from typing import Any
from unittest import mock

from plotarmor import passport as passports
from plotarmor.contract import RunResult
from plotarmor.runtime import to_run
from plotarmor.schema import ActionReceipt, Event, Passport, Payload, RunEnded, ToolCall, sha256_of
from plotarmor.service.runs import judge
from tests.passport_cases import ORG, PROJECT, recorded
from tests.service_support import ServiceCase, ServiceProcess


class ProductionPassportTest(ServiceCase):
    def setUp(self) -> None:
        super().setUp()
        self.writer = self.key(ORG, PROJECT, ("ingest",))
        self.reader = self.key(ORG, PROJECT, ("read",))

    def send(self, events: list[Event], complete: bool = True, size: int = 3) -> None:
        """In small batches, as they arrive from an agent that is still at work."""
        for start in range(0, len(events), size):
            batch = events[start : start + size]
            body = {
                "events": [event.to_dict() for event in batch],
                "complete": complete and start + size >= len(events),
            }
            self.assertEqual(
                self.call("POST", f"/v1/runs/{events[0].run_id}/events", self.writer, body),
                (200, {"stored": len(batch)}),
            )

    def get(self, run_id: str, part: str) -> Any:
        status, body = self.call("GET", f"/v1/runs/{run_id}/{part}", self.reader)
        self.assertEqual(status, 200, body)
        return body

    def checked(self, name: str) -> tuple[Passport, RunResult, list[ActionReceipt]]:
        """What the service says about a recorded run, after it was computed again from its evidence."""
        given = recorded(name)
        self.send(given)
        run_id = given[0].run_id
        found = Passport.from_dict(self.get(run_id, "passport"))
        result = RunResult.from_dict(self.get(run_id, "result"))
        page = self.call("GET", f"/v1/action-receipts?run_id={run_id}", self.reader)[1]
        receipts = [ActionReceipt.from_dict(record) for record in page["records"]]

        kept = [Event.from_dict(event) for event in self.get(run_id, "events?limit=200")["records"]]
        self.assertEqual(kept, given, "the service gives back every event as it was sent")
        self.assertEqual(found.events_sha256, sha256_of([event.to_dict() for event in kept]))
        again, actions = judge(kept, (), run_id)
        self.assertEqual(result, again)
        result.verify_against(to_run(kept))
        self.assertEqual(found.result_sha256, sha256_of(result.to_dict()))
        self.assertEqual(receipts, list(actions or ()))
        self.assertEqual(
            found, passports.finalize(kept, run_id, result=again, receipts=passports.Receipts(actions))
        )
        self.assertEqual((found.final, found.plane, found.lost_events), (True, "production", 0))
        return found, result, receipts

    @staticmethod
    def statuses(result: RunResult) -> dict[str, str]:
        return {finding.check: str(finding.status) for finding in result.findings}

    @staticmethod
    def missing(found: Passport) -> dict[str, tuple[str, ...]]:
        return {str(section.name): section.missing for section in found.sections if section.missing}

    def test_the_good_run_shows_one_refund_with_its_evidence(self) -> None:
        found, result, receipts = self.checked("guarded")
        checks = self.statuses(result)
        self.assertEqual(checks["idempotency.no_duplicate_actions"], "met")
        self.assertEqual(checks["outcome.requested_effects"], "met")
        (receipt,) = receipts
        self.assertEqual((receipt.effect_id, receipt.confirmed_by), ("refund-1", "read_back"))
        self.assertIn(receipt.receipt_id, [id for section in found.sections for id in section.receipt_ids])
        # The service has neither prices nor claim types. The passport says so, and it is not a pass.
        self.assertEqual(sorted(self.missing(found)), ["claims", "cost"])
        self.assertEqual(checks["receipts.final_claims"], "not_assessed")
        self.assertNotEqual(found.verdict, "PASS")

    def test_the_bad_run_shows_two_refunds_for_one_request(self) -> None:
        found, result, receipts = self.checked("unguarded")
        checks = self.statuses(result)
        self.assertEqual(checks["idempotency.no_duplicate_actions"], "not_met")
        self.assertEqual(checks["outcome.requested_effects"], "not_met")
        self.assertEqual((found.verdict, receipts), ("BLOCK", []))

    def test_non_object_arguments_do_not_break_passport_generation(self) -> None:
        given = recorded("guarded")
        bad = [
            replace(event, body=replace(event.body, arguments=Payload.of(["not", "an", "object"])))
            if isinstance(event.body, ToolCall) else event
            for event in given
        ]
        self.send(bad)
        run_id = bad[0].run_id
        status, found = self.call("GET", f"/v1/runs/{run_id}/passport", self.reader)
        self.assertEqual(status, 200, found)
        status, result = self.call("GET", f"/v1/runs/{run_id}/result", self.reader)
        self.assertEqual(status, 200, result)
        checks = self.statuses(RunResult.from_dict(result))
        self.assertEqual(checks["receipts.final_claims"], "not_assessed")
        self.assertNotEqual(found["verdict"], "PASS")
        status, receipts = self.call("GET", f"/v1/action-receipts?run_id={run_id}", self.reader)
        self.assertEqual((status, receipts["records"]), (200, []))

    def test_a_run_that_arrives_twice_and_from_the_start_again_has_the_same_passport(self) -> None:
        first = self.checked("guarded")
        events = recorded("guarded")
        for event in events:  # a sender that lost its place
            body = {"events": [event.to_dict()], "complete": False}
            path = f"/v1/runs/{event.run_id}/events"
            self.assertEqual(self.call("POST", path, self.writer, body)[0], 200)
        self.assertEqual(Passport.from_dict(self.get(events[0].run_id, "passport")), first[0])
        self.empty()
        self.assertEqual(self.checked("guarded"), first)

    def test_a_lost_event_is_never_a_check_that_was_met(self) -> None:
        """The same good run, but the agent could not store what the target system held at the end."""
        whole = recorded("guarded")
        kept = [event for event in whole if event.body.kind != "effects_read"]
        lossy = [
            replace(event, seq=seq, body=replace(event.body, lost_events=1))
            if isinstance(event.body, RunEnded)
            else replace(event, seq=seq)
            for seq, event in enumerate(kept, 1)
        ]
        self.assertEqual(len(lossy), len(whole) - 1)
        self.send(lossy)
        run_id = lossy[0].run_id
        found = Passport.from_dict(self.get(run_id, "passport"))
        self.assertEqual((found.final, found.lost_events), (True, 1))
        self.assertIn("outcome", self.missing(found))
        checks = self.statuses(RunResult.from_dict(self.get(run_id, "result")))
        self.assertEqual(checks["outcome.requested_effects"], "not_assessed")
        self.assertEqual(checks["idempotency.no_duplicate_actions"], "not_assessed")
        self.assertNotEqual(found.verdict, "PASS")

    def test_an_agent_that_dies_leaves_an_open_passport_and_then_one_that_says_what_is_missing(self) -> None:
        events = recorded("guarded")[:4]  # up to the answer that got lost
        run_id = events[0].run_id
        self.send(events, complete=False)
        self.assertFalse(self.get(run_id, "passport")["final"])
        two_days = 2 * 24 * 60 * 60
        with mock.patch("plotarmor.service.runs._now_ms", lambda _: int((time.time() + two_days) * 1000)):
            found = Passport.from_dict(self.get(run_id, "passport"))
        self.assertEqual((found.final, found.ended_at_ms, found.last_seq), (True, None, 4))
        self.assertIn("outcome", self.missing(found))
        self.assertNotEqual(found.verdict, "PASS")
        checks = self.statuses(RunResult.from_dict(self.get(run_id, "result")))
        self.assertEqual(checks["outcome.requested_effects"], "not_assessed")
        self.assertEqual(checks["idempotency.no_duplicate_actions"], "not_assessed")

    def test_a_service_that_is_killed_between_two_batches_loses_nothing(self) -> None:
        expected = self.checked("guarded")[0]
        self.empty()
        service = ServiceProcess(self.service_url)
        self.addCleanup(service.kill)
        self.url = service.start()
        events = recorded("guarded")
        self.send(events[:5], complete=False)
        service.kill()
        service.start()
        self.assertFalse(self.get(events[0].run_id, "passport")["final"])
        self.send(events[5:])
        self.assertEqual(Passport.from_dict(self.get(events[0].run_id, "passport")), expected)

    def test_no_other_project_sees_the_run_or_can_write_to_it(self) -> None:
        self.checked("guarded")
        events = recorded("guarded")
        run_id = events[0].run_id
        for place in (("org-2", PROJECT), (ORG, "project-2")):
            other = self.key(*place)
            for part in ("passport", "result", "events"):
                self.assertEqual(self.call("GET", f"/v1/runs/{run_id}/{part}", other)[0], 404)
            for path in ("/v1/passports", f"/v1/action-receipts?run_id={run_id}"):
                self.assertEqual(self.call("GET", path, other), (200, {"records": [], "next_cursor": None}))
            body = {"events": [events[0].to_dict()]}
            self.assertEqual(self.call("POST", f"/v1/runs/{run_id}/events", other, body)[0], 403)


if __name__ == "__main__":
    unittest.main()
