"""API-013: contract coverage for stored evidence addresses."""

from __future__ import annotations

import unittest

from plotarmor import certificate
from tests.certificate_support import Project, key
from tests.service_support import ServiceCase


class ServiceContractTest(ServiceCase):
    def publish(self) -> tuple[str, str, dict, dict]:
        project = Project()
        assessment = project.assess()
        issued = certificate.issue(assessment, assessment.created_at_ms + 1_000)
        assert issued is not None
        signed = project.sign(issued, key())
        token = self.key("org-demo", "project-demo", scopes=("ingest", "read", "assess", "admin"))
        for run_id in ("run-1", "run-2"):
            events = []
            after = 0
            while page := project.events.read("org-demo", "project-demo", run_id, after):
                events.extend(event.to_dict() for event in page)
                after = page[-1].seq
            self.assertEqual(
                self.call("POST", f"/v1/runs/{run_id}/events", token, {"events": events, "complete": True})[0],
                200,
            )
        records = [assessment.to_dict(), *(record.to_dict() for record in project.records.rows.values())]
        self.assertEqual(
            self.call("POST", "/v1/assessments", token, {"assessment": assessment.to_dict(), "records": records})[0],
            200,
        )
        body = {"certificate": signed.to_dict(), "keys": certificate.KeyList((key().public,)).to_dict()}
        self.assertEqual(self.call("POST", "/v1/certificates", token, body)[0], 200)
        return token, signed.certificate_id, assessment.to_dict(), body

    def test_right_scope_reads_each_stored_address(self) -> None:
        token, certificate_id, assessment, _ = self.publish()
        assessment_id = assessment["assessment_id"]
        paths = (
            f"/v1/assessments/{assessment_id}",
            f"/v1/assessments/{assessment_id}/report",
            f"/v1/assessments/{assessment_id}/toolcert",
            "/v1/assessments",
            "/v1/certificates",
            f"/v1/certificates/{certificate_id}",
            "/v1/drift-reports",
        )
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", path, token)[0], 200)
        self.assertEqual(self.call("POST", f"/v1/certificates/{certificate_id}:verify", token, {})[0], 200)

    def test_wrong_scope_rejects_each_mutating_address(self) -> None:
        token = self.key("org-demo", "project-demo", scopes=("read",))
        for path in (
            "/v1/assessments",
            "/v1/certificates",
            "/v1/certificates/certificate-none:revoke",
            "/v1/drift-reports",
            "/v1/key:revoke",
            "/v1/keys/key-none:revoke",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.call("POST", path, token, {})[0], 403)

    def test_another_tenant_sees_nothing(self) -> None:
        token, certificate_id, assessment, _ = self.publish()
        other = self.key("other-org", "project-demo", scopes=("read", "admin"))
        assessment_id = assessment["assessment_id"]
        for path in (
            f"/v1/assessments/{assessment_id}",
            f"/v1/assessments/{assessment_id}/report",
            f"/v1/assessments/{assessment_id}/toolcert",
            f"/v1/certificates/{certificate_id}",
        ):
            with self.subTest(path=path):
                ours = self.call("GET", path, token)
                self.assertEqual(self.call("GET", path, other), self.call("GET", path.replace(assessment_id, "none").replace(certificate_id, "none"), other))
                self.assertEqual(ours[0], 200)
        self.assertEqual(self.call("POST", f"/v1/certificates/{certificate_id}:verify", other, {})[0], 404)
        self.assertEqual(self.call("POST", f"/v1/certificates/{certificate_id}:revoke", other, {"reason": "test"})[0], 404)

    def test_wrong_body_is_bad_and_repeating_a_request_is_safe(self) -> None:
        token, certificate_id, assessment, certificate_body = self.publish()
        for path in (
            "/v1/assessments",
            "/v1/certificates",
            f"/v1/certificates/{certificate_id}:revoke",
            "/v1/drift-reports",
            "/v1/key:revoke",
            "/v1/keys/key-none:revoke",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.call("POST", path, token, {})[0], 400)
        records = {"assessment": assessment, "records": [assessment]}
        self.assertEqual(self.call("POST", "/v1/assessments", token, records)[0], 200)
        self.assertEqual(self.call("POST", "/v1/certificates", token, certificate_body)[0], 200)


if __name__ == "__main__":
    unittest.main()
