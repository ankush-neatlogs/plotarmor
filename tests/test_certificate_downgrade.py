"""QA-010: missing or stale evidence blocks reassessment but issued material still verifies."""

from __future__ import annotations

import unittest
from dataclasses import replace

from plotarmor import certificate as c
from plotarmor import schema as s
from plotarmor.contract import Status, Verdict
from plotarmor.schema import ClaimName as N
from plotarmor.schema import VerificationState as V
from tests.certificate_support import (
    AGENT,
    DAY,
    ORG,
    POLICY,
    PROJECT,
    REFUND,
    START,
    Project,
    good_results,
    key,
)

NOW = START + 2 * DAY


def status_of(assessment: s.Assessment, name: N) -> Status:
    return next(claim.status for claim in assessment.claims if claim.claim is name)


class DowngradeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project()
        self.results = good_results()
        self.key = key()
        self.keys = c.KeyList((self.key.public,))
        self.revocations = c.Revocations(ORG, PROJECT, NOW, project_wide=True)

    def reassess(self) -> s.Assessment:
        return c.assess_build(
            org_id=ORG,
            project_id=PROJECT,
            agent=AGENT,
            tools=(REFUND,),
            policy=POLICY,
            results=list(self.results.values()),
            evidence=self.project.evidence(),
            created_at_ms=START + DAY,
        )

    def verify(self, signed: s.UnverifiedCertificate) -> s.Verification:
        return c.verify(signed, self.keys, NOW, self.revocations)

    def assert_valid(self, signed: s.UnverifiedCertificate) -> None:
        found = self.verify(signed)
        self.assertIs(found.state, V.VALID)
        self.assertTrue(found.certified)

    def valid_certificate(self) -> tuple[s.Assessment, s.Certificate, s.UnverifiedCertificate]:
        assessment = self.project.assess()
        self.assertIs(assessment.verdict, Verdict.PASS)
        certificate = c.issue(assessment, START + DAY + 1000)
        assert certificate is not None
        signed = self.project.sign(certificate, self.key)
        self.assert_valid(signed)
        return assessment, certificate, signed

    def test_missing_claim_evidence_blocks_reassessment_but_signed_verifies(self) -> None:
        assessment, certificate, signed = self.valid_certificate()
        cases = (
            (N.TOOLCERT, Verdict.BLOCK),
            (N.CHAOSBENCH, Verdict.BLOCK),
            (N.STABILITY, Verdict.BLOCK),
            (N.RECEIPTS, Verdict.BLOCK),
            (N.ECONOMICS, Verdict.WARN),
        )
        for name, verdict in cases:
            with self.subTest(claim=name):
                self.assert_valid(signed)
                ref = next(claim for claim in assessment.claims if claim.claim is name).records[0]
                row_key = (ORG, PROJECT, c.KINDS[ref.record_type], ref.record_id)
                row = self.project.records.rows.pop(row_key)
                try:
                    fresh = self.reassess()
                    self.assertIs(fresh.verdict, verdict)
                    self.assertIs(status_of(fresh, name), Status.NOT_ASSESSED)
                    made = c.issue(fresh, START + DAY + 1000)
                    if verdict is Verdict.BLOCK:
                        self.assertIsNone(made)
                    else:
                        assert made is not None
                        self.assertEqual(made.kind, "baseline")
                        baseline = self.project.sign(made, self.key)
                        found = self.verify(baseline)
                        self.assertIs(found.state, V.NOT_CERTIFIED)
                        self.assertTrue(found.usable)
                        self.assertFalse(found.certified)
                    with self.assertRaises(s.ContractError):
                        c.sign(certificate, self.key, self.project.evidence())
                    self.assertTrue(c.unsupported(assessment, self.project.evidence()))
                    self.assert_valid(signed)
                finally:
                    self.project.records.rows[row_key] = row
                restored = self.reassess()
                self.assertIs(restored.verdict, Verdict.PASS)
                restored_certificate = c.issue(restored, START + DAY + 1000)
                assert restored_certificate is not None
                self.assert_valid(self.project.sign(restored_certificate, self.key))

    def test_missing_run_event_blocks_reassessment_but_signed_verifies(self) -> None:
        assessment, certificate, signed = self.valid_certificate()
        self.assert_valid(signed)
        row_key = (ORG, PROJECT, "run-1", 7)
        event = self.project.events.rows.pop(row_key)
        try:
            fresh = self.reassess()
            self.assertIs(fresh.verdict, Verdict.BLOCK)
            self.assertEqual(
                {status_of(fresh, name) for name in (N.TOOLCERT, N.CHAOSBENCH, N.STABILITY, N.RECEIPTS)},
                {Status.NOT_ASSESSED},
            )
            self.assertIsNone(c.issue(fresh, START + DAY + 1000))
            self.assertTrue(c.unsupported(assessment, self.project.evidence()))
            with self.assertRaises(s.ContractError):
                c.sign(certificate, self.key, self.project.evidence())
            self.assert_valid(signed)
        finally:
            self.project.events.rows[row_key] = event
        restored = self.reassess()
        self.assertIs(restored.verdict, Verdict.PASS)
        made = c.issue(restored, START + DAY + 1000)
        assert made is not None
        self.assert_valid(self.project.sign(made, self.key))

    def test_stale_event_blocks_reassessment_but_signed_verifies(self) -> None:
        assessment, certificate, signed = self.valid_certificate()
        self.assert_valid(signed)
        row_key = (ORG, PROJECT, "run-1", 7)
        event = self.project.events.rows[row_key]
        self.project.events.rows[row_key] = replace(event, body=s.RunEnded(s.RunOutcome.FAILED))
        try:
            fresh = self.reassess()
            self.assertIs(fresh.verdict, Verdict.BLOCK)
            self.assertIs(status_of(fresh, N.RECEIPTS), Status.NOT_ASSESSED)
            self.assertIsNone(c.issue(fresh, START + DAY + 1000))
            supported = c.supported(assessment, self.project.evidence())
            self.assertIs(s.decide(supported), Verdict.BLOCK)
            self.assertTrue(c.unsupported(assessment, self.project.evidence()))
            with self.assertRaises(s.ContractError):
                c.sign(certificate, self.key, self.project.evidence())
            self.assert_valid(signed)
        finally:
            self.project.events.rows[row_key] = event
        restored = self.reassess()
        self.assertIs(restored.verdict, Verdict.PASS)
        made = c.issue(restored, START + DAY + 1000)
        assert made is not None
        self.assert_valid(self.project.sign(made, self.key))


if __name__ == "__main__":
    unittest.main()
