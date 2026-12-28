"""Deterministic interleavings at the run service boundary, without a database server."""

from __future__ import annotations

import unittest
from contextlib import nullcontext
from dataclasses import replace
from typing import Any
from unittest.mock import patch

from plotarmor import passport
from plotarmor.contract import RunResult, Status
from plotarmor.interfaces import Page
from plotarmor.runtime import to_run
from plotarmor.schema import (
    ActionReceipt,
    Decision,
    Delegation,
    Event,
    ExternalAction,
    Passport,
    ShieldDecision,
    sha256_of,
)
from plotarmor.service import runs
from tests.certificate_support import (
    ORG,
    PROJECT,
    READ,
    REFUND,
    START,
    MemoryEvents,
    MemoryRecords,
    answer,
    call,
    context,
    ended,
    events,
    final,
)


def write_events() -> list[Event]:
    action = ExternalAction.of(context(), REFUND, call().arguments.value)
    permit = ShieldDecision("call-1", Decision.RUN, True, "New.", action.key, 1, 1, "call-1", ())
    return events(context(), call(), permit, answer(), final(), ended(), READ)


class SnapshotEvents(MemoryEvents):
    def snapshot(self, org_id: str, project_id: str) -> Any:
        return nullcontext(self)


class LateRead(SnapshotEvents):
    def __init__(self, work: list[Event]) -> None:
        super().__init__(work[:-1])
        self.late = work[-1]

    def read(self, org_id: str, project_id: str, run_id: str, after_seq: int = 0) -> list[Event]:
        page = super().read(org_id, project_id, run_id, after_seq)
        if not page and not super().read(org_id, project_id, run_id, self.late.seq - 1):
            self.append(self.late)
        return page


class Records(MemoryRecords):
    interrupted = False

    def put(self, org_id: str, project_id: str, record: Any) -> None:
        if self.interrupted and isinstance(record, ActionReceipt):
            raise OSError("receipt unavailable")
        super().put(org_id, project_id, record)

    def put_all(self, org_id: str, project_id: str, records: list[Any]) -> None:
        before = self.rows.copy()
        try:
            for record in records:
                self.put(org_id, project_id, record)
        except Exception:
            self.rows = before
            raise


class EvidenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.work = write_events()
        self.events = LateRead(self.work)
        self.records = Records()
        self.open = passport.open_passport(self.work[0])
        self.records.put(ORG, PROJECT, self.open)

    def settle(self) -> Passport:
        with patch.object(runs, "_now_ms", return_value=START + 120_000):
            return runs.settle(None, self.events, self.records, ORG, PROJECT, "run-1")

    def test_a_late_effect_cannot_change_the_result_or_the_receipt_of_the_snapshot(self) -> None:
        found = self.settle()
        snapshot = self.work[:-1]
        self.assertEqual(self.events.read(ORG, PROJECT, "run-1", 6), self.work[-1:])
        self.assertEqual(found.events_sha256, sha256_of([event.to_dict() for event in snapshot]))
        result = self.records.get(ORG, PROJECT, RunResult, "run-1")
        checks = {f.check: f.status for f in result.findings}
        self.assertEqual(checks["outcome.requested_effects"], Status.NOT_ASSESSED)
        result.verify_against(to_run(snapshot))
        self.assertEqual(found.result_sha256, sha256_of(result.to_dict()))
        (receipt,) = passport.action_receipts(snapshot)
        self.assertEqual(self.records.get(ORG, PROJECT, ActionReceipt, receipt.receipt_id), receipt)
        self.assertEqual(self.settle(), found)

    def test_a_lost_receipt_leaves_the_passport_open_and_a_retry_publishes_all_evidence(self) -> None:
        self.records.interrupted = True
        with self.assertRaisesRegex(OSError, "receipt unavailable"):
            self.settle()
        self.assertEqual(self.records.get(ORG, PROJECT, Passport, "run-1"), self.open)
        self.assertIsNone(self.records.get(ORG, PROJECT, RunResult, "run-1"))
        self.records.interrupted = False
        found = self.settle()
        self.assertTrue(found.final)
        (receipt,) = passport.action_receipts(self.work)
        self.assertIn(receipt.receipt_id, [id for section in found.sections for id in section.receipt_ids])
        self.assertEqual(self.records.get(ORG, PROJECT, ActionReceipt, receipt.receipt_id), receipt)
        self.records.get(ORG, PROJECT, RunResult, "run-1").verify_against(to_run(self.work))
        self.assertEqual(self.settle(), found)

    def test_active_runs_on_the_first_page_do_not_hide_an_older_completed_run(self) -> None:
        active = [events(context(f"active-{i}")) for i in range(20)]
        source = SnapshotEvents(*active, self.work)
        first = Page(tuple(passport.open_passport(run[0]) for run in active), "older")
        last = Page((self.open,), None)

        def page(*args: Any, cursor: str | None = None, **kwargs: Any) -> Page:
            return first if cursor is None else last

        with patch.object(self.records, "list", page), patch.object(runs, "_now_ms", return_value=START + 120_000):
            runs.settle_open(None, source, self.records, ORG, PROJECT)
        self.assertTrue(self.records.get(ORG, PROJECT, Passport, "run-1").final)
        self.assertFalse(self.records.get(ORG, PROJECT, Passport, "active-0").final)

    def test_a_child_result_does_not_name_the_parent_or_a_sibling(self) -> None:
        parent = events(context(), Delegation("child", "agent"), Delegation("other", "agent"), ended())
        child = events(context("child", parent_run_id="run-1", root_run_id="run-1"), ended())
        other = events(context("other", parent_run_id="run-1", root_run_id="run-1"), ended())
        source = SnapshotEvents(parent, child, other)
        with patch.object(runs, "_now_ms", return_value=START + 120_000):
            found = runs.settle(None, source, self.records, ORG, PROJECT, "child")
        self.assertEqual(found.run_id, "child")
        self.records.get(ORG, PROJECT, RunResult, "child").verify_against(to_run(child))

    def test_a_conflicting_receipt_cannot_be_substituted_for_the_one_in_the_snapshot(self) -> None:
        (receipt,) = passport.action_receipts(self.work)
        self.records.put(ORG, PROJECT, replace(receipt, effect_id="another-effect"))
        with self.assertRaises(runs.Conflict):
            self.settle()
        self.assertEqual(self.records.get(ORG, PROJECT, Passport, "run-1"), self.open)
        self.assertIsNone(self.records.get(ORG, PROJECT, RunResult, "run-1"))
