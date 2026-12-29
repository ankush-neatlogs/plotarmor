"""API-002 to API-011: stored assessments, certificates and drift."""

from __future__ import annotations

import unittest
from unittest import mock

from plotarmor import certificate
from tests.certificate_support import Project, key
from tests.service_support import ServiceCase


class AssessmentCertificateTest(ServiceCase):
    def test_assessment_parts_certificate_and_verification_use_stored_evidence(self) -> None:
        project = Project()
        assessment = project.assess()
        signing_key = key()
        issued = certificate.issue(assessment, assessment.created_at_ms + 1_000)
        self.assertIsNotNone(issued)
        assert issued is not None
        signed = project.sign(issued, signing_key)
        records = [assessment.to_dict(), *(record.to_dict() for record in project.records.rows.values())]
        assess_key = self.key("org-demo", "project-demo", scopes=("ingest", "assess", "read", "admin"))
        for run_id in ("run-1", "run-2"):
            events = []
            after = 0
            while page := project.events.read("org-demo", "project-demo", run_id, after):
                events.extend(event.to_dict() for event in page)
                after = page[-1].seq
            self.assertEqual(
                self.call("POST", f"/v1/runs/{run_id}/events", assess_key, {"events": events, "complete": True})[0],
                200,
            )
        status, stored = self.call(
            "POST", "/v1/assessments", assess_key, {"assessment": assessment.to_dict(), "records": records}
        )
        self.assertEqual(
            self.call(
                "POST",
                "/v1/assessments",
                assess_key,
                {"assessment": assessment.to_dict(), "records": records},
            ),
            (200, stored),
        )
        for part in ("toolcert", "chaosbench", "stability", "receipts", "economics"):
            self.assertEqual(self.call("GET", f"/v1/assessments/{assessment.assessment_id}/{part}", assess_key)[0], 200)
        report = self.call("GET", f"/v1/assessments/{assessment.assessment_id}/report", assess_key)[1]
        self.assertEqual(set(report["parts"]), {"toolcert", "chaosbench", "stability", "receipts", "economics"})

        status, stored_certificate = self.call(
            "POST",
            "/v1/certificates",
            assess_key,
            {"certificate": signed.to_dict(), "keys": certificate.KeyList((signing_key.public,)).to_dict()},
        )
        self.assertEqual(
            self.call(
                "POST",
                "/v1/certificates",
                assess_key,
                {"certificate": signed.to_dict(), "keys": certificate.KeyList((signing_key.public,)).to_dict()},
            ),
            (200, stored_certificate),
        )
        with mock.patch("plotarmor.service.certificates.now_ms", return_value=assessment.created_at_ms + 1_000):
            status, answer = self.call("POST", f"/v1/certificates/{signed.certificate_id}:verify", assess_key, {})
        self.assertEqual((status, answer["state"]), (200, "valid"), answer)

        other = self.key("other-org", "project-demo", scopes=("read",))
        self.assertEqual(self.call("GET", f"/v1/certificates/{signed.certificate_id}", other)[0], 404)

        status, revoked = self.call(
            "POST",
            f"/v1/certificates/{signed.certificate_id}:revoke",
            assess_key,
            {"reason": "synthetic test withdrawal"},
        )
        self.assertEqual((status, revoked["certificate_id"]), (200, signed.certificate_id))
        status, answer = self.call("POST", f"/v1/certificates/{signed.certificate_id}:verify", assess_key, {})
        self.assertEqual((status, answer["state"]), (200, "revoked"))


if __name__ == "__main__":
    unittest.main()
