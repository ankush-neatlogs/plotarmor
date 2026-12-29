"""API-002 to API-011: stored assessments, certificates and drift."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor import certificate
from plotarmor.cli import assess as cli_assess
from plotarmor.cli.records import KINDS, DirectoryEvents, DirectoryRecords
from plotarmor.contract import Verdict
from plotarmor.schema import UnverifiedCertificate
from tests.certificate_support import Project, key
from tests.service_support import ServiceCase


class AssessmentCertificateTest(ServiceCase):
    def test_assess_cannot_change_signing_keys(self) -> None:
        project = Project()
        assessment = project.assess()
        issued = certificate.issue(assessment, assessment.created_at_ms + 1_000)
        assert issued is not None
        signed = project.sign(issued, key())
        assess_key = self.key("org-demo", "project-demo", scopes=("assess",))
        status, answer = self.call(
            "POST",
            "/v1/certificates",
            assess_key,
            {"certificate": signed.to_dict(), "keys": certificate.KeyList((key().public,)).to_dict()},
        )
        self.assertEqual((status, answer["error"]["code"]), (403, "not_permitted"))
        import psycopg

        with psycopg.connect(self.admin_url) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM plotarmor.certificate_keys").fetchone(), (0,))

    def test_withdrawn_signing_key_cannot_be_restored(self) -> None:
        project = Project()
        assessment = project.assess()
        issued = certificate.issue(assessment, assessment.created_at_ms + 1_000)
        assert issued is not None
        signed = project.sign(issued, key())
        admin = self.key("org-demo", "project-demo", scopes=("assess", "admin"))
        original = certificate.KeyList((key().public,)).to_dict()
        self.assertEqual(self.call("POST", "/v1/certificates", admin, {"certificate": signed.to_dict(), "keys": original})[0], 200)
        withdrawn = certificate.KeyList((key().public.__class__(key().public.key_id, key().public.public_key, 1, "leaked"),)).to_dict()
        self.assertEqual(self.call("POST", "/v1/certificates", admin, {"certificate": signed.to_dict(), "keys": withdrawn, "reason": "leaked"})[0], 200)
        status, answer = self.call("POST", "/v1/certificates", admin, {"certificate": signed.to_dict(), "keys": original, "reason": "restore"})
        self.assertEqual((status, answer["error"]["code"]), (409, "conflict"))
        self.assertIn("Make a new key", answer["error"]["message"])
        import psycopg

        with psycopg.connect(self.admin_url) as connection:
            self.assertEqual(connection.execute("SELECT withdrawn_at_ms FROM plotarmor.certificate_keys").fetchone()[0], 1)
            self.assertEqual(
                connection.execute("SELECT count(*) FROM plotarmor.audit_events WHERE action = 'certificate_key.reactivation_refused'").fetchone(),
                (1,),
            )

    def test_revocation_reason_and_self_revocation_errors_are_clear(self) -> None:
        admin = self.key("org-1", "project-1", scopes=("admin", "read"))
        key_id = self.call("GET", "/v1/key", admin)[1]["key_id"]
        status, answer = self.call("POST", "/v1/key:revoke", admin, {"key_id": key_id, "reason": "leaked"})
        self.assertEqual((status, answer["error"]["code"]), (409, "self_revocation"))
        status, answer = self.call("POST", "/v1/key:revoke", admin, {"key_id": "key-other", "reason": ""})
        self.assertEqual((status, answer["error"]["code"]), (400, "invalid"))
        status, answer = self.call("POST", "/v1/key:revoke", admin, {"key_id": "key-other", "reason": "missing"})
        self.assertEqual((status, answer["error"]["code"]), (404, "not_found"))

    def test_concurrent_certificate_revocations_have_one_success_and_one_audit(self) -> None:
        project = Project()
        assessment = project.assess()
        issued = certificate.issue(assessment, assessment.created_at_ms + 1_000)
        assert issued is not None
        signed = project.sign(issued, key())
        admin = self.key("org-demo", "project-demo", scopes=("assess", "admin"))
        self.assertEqual(
            self.call(
                "POST",
                "/v1/certificates",
                admin,
                {"certificate": signed.to_dict(), "keys": certificate.KeyList((key().public,)).to_dict()},
            )[0],
            200,
        )
        gate = threading.Barrier(2)
        answers: list[tuple[int, Any]] = []

        def revoke() -> None:
            gate.wait()
            answers.append(
                self.call(
                    "POST",
                    f"/v1/certificates/{signed.certificate_id}:revoke",
                    admin,
                    {"reason": "test"},
                )
            )

        threads = [threading.Thread(target=revoke) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(sorted(status for status, _ in answers), [200, 409])
        import psycopg

        with psycopg.connect(self.admin_url) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM plotarmor.audit_events WHERE action = 'certificate.revoked'"
                ).fetchone(),
                (1,),
            )

    def test_baseline_and_unknown_certificate_kind_never_release(self) -> None:
        project = Project()
        baseline = project.certificate(Verdict.WARN)
        signed = project.sign(baseline, key())
        admin = self.key("org-demo", "project-demo", scopes=("ingest", "assess", "read", "admin"))
        records = [baseline.assessment.to_dict(), *(record.to_dict() for record in project.records.rows.values())]
        self._upload_project(project, admin, records)
        self.assertEqual(
            self.call(
                "POST",
                "/v1/certificates",
                admin,
                {"certificate": signed.to_dict(), "keys": certificate.KeyList((key().public,)).to_dict()},
            )[0],
            200,
        )
        report = self.call("GET", f"/v1/assessments/{baseline.assessment.assessment_id}/report", admin)[1]
        self.assertNotEqual(report["verdict"], "PASS")
        self.assertNotIn("may be released", report["title"])
        self.assertEqual(report["certificate"]["kind"], "baseline")
        unknown = signed.to_dict()
        payload = json.loads(unknown["payload"])
        payload["kind"] = "future"
        unknown["payload"] = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        status, answer = self.call("POST", "/v1/certificates", admin, {"certificate": unknown})
        self.assertEqual((status, answer["error"]["code"]), (400, "invalid"))

    def _upload_project(self, project: Project, key_value: str, records: list[dict[str, Any]]) -> None:
        for run_id in ("run-1", "run-2"):
            events = []
            after = 0
            while page := project.events.read("org-demo", "project-demo", run_id, after):
                events.extend(event.to_dict() for event in page)
                after = page[-1].seq
            self.assertEqual(
                self.call("POST", f"/v1/runs/{run_id}/events", key_value, {"events": events, "complete": True})[0],
                200,
            )
        self.assertEqual(
            self.call(
                "POST",
                "/v1/assessments",
                key_value,
                {"assessment": records[0], "records": records},
            )[0],
            200,
        )


    def test_missing_part_is_not_pass_and_reports_actions_and_problems(self) -> None:
        project = Project()
        assessment = project.assess()
        key_value = self.key("org-demo", "project-demo", scopes=("ingest", "assess", "read"))
        records = [
            assessment.to_dict(),
            *(record.to_dict() for record in project.records.rows.values() if type(record).__name__ != "OutcomeEconomics"),
        ]
        self._upload_project(project, key_value, records)
        report = self.call("GET", f"/v1/assessments/{assessment.assessment_id}/report", key_value)[1]
        self.assertNotEqual(report["verdict"], "PASS")
        self.assertNotIn("may be released", report["title"])
        self.assertIn("Actions", {area["name"] for area in report["areas"]})
        self.assertTrue(report["problems"])
        self.assertEqual(
            self.call("GET", f"/v1/assessments/{assessment.assessment_id}/economics", key_value)[0],
            404,
        )

    def test_cli_assessment_run_result_uploads_and_reports_in_service(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "assessment"
            signing_path = Path(folder) / "signing.pem"
            done = cli_assess.assess(directory, repeats=2, guard=True, key=certificate.LocalKey.create(signing_path))
            service_key = self.key(*cli_assess.SCOPE, scopes=("ingest", "assess", "read", "admin"))
            events = DirectoryEvents(directory)
            for run_id in done.assessment.run_ids:
                rows = events.read(*cli_assess.SCOPE, run_id)
                self.assertEqual(
                    self.call(
                        "POST",
                        f"/v1/runs/{run_id}/events",
                        service_key,
                        {"events": [event.to_dict() for event in rows], "complete": True},
                    )[0],
                    200,
                )
            stored = DirectoryRecords(directory)
            records = [
                record.to_dict()
                for kind in KINDS.values()
                for record in stored.every(*cli_assess.SCOPE, kind)
            ]
            keys = json.loads((directory / "keys.json").read_text(encoding="utf-8"))
            status, body = self.call(
                "POST",
                "/v1/assessments",
                service_key,
                {"assessment": done.assessment.to_dict(), "records": records, "keys": keys},
            )
            self.assertEqual(status, 200, body)
            signed = stored.every(*cli_assess.SCOPE, UnverifiedCertificate)[0]
            self.assertEqual(self.call("POST", "/v1/certificates", service_key, {"certificate": signed.to_dict()})[0], 200)
            report = self.call("GET", f"/v1/assessments/{done.assessment.assessment_id}/report", service_key)[1]
            self.assertEqual(report["assessment"]["assessment_id"], done.assessment.assessment_id)
            self.assertIn("economics", report["parts"])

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
        self._upload_project(project, assess_key, records)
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
        self.assertEqual(status, 200)
        self.assertEqual(
            self.call(
                "POST",
                "/v1/certificates",
                assess_key,
                {"certificate": signed.to_dict(), "keys": certificate.KeyList((signing_key.public,)).to_dict()},
            ),
            (200, stored_certificate),
        )
        with mock.patch(
            "plotarmor.service.certificates.now_ms",
            return_value=signed.read_unverified().expires_at_ms + 1,
        ):
            expired = self.call("GET", f"/v1/assessments/{assessment.assessment_id}/report", assess_key)[1]
        self.assertEqual(expired["verdict"], "BLOCK")
        self.assertIn("expired", expired["title"])
        self.assertIn(str(signed.read_unverified().expires_at_ms), expired["reason"])

        import psycopg

        with psycopg.connect(self.admin_url) as connection:
            rows = connection.execute(
                "SELECT action, subject_id, reason FROM plotarmor.audit_events "
                "WHERE action = 'certificate_key.changed'"
            ).fetchall()
            self.assertEqual(len(rows), 1, rows)
        status, answer = self.call(
            "POST",
            f"/v1/certificates/{signed.certificate_id}:revoke",
            assess_key,
            {"reason": ""},
        )
        self.assertEqual((status, answer["error"]["code"]), (400, "invalid"))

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
        report = self.call("GET", f"/v1/assessments/{assessment.assessment_id}/report", assess_key)[1]
        self.assertEqual(report["verdict"], "BLOCK")
        self.assertIn("withdrawn", report["title"])
        self.assertIn("synthetic test withdrawal", report["reason"])
        self.assertIn(str(revoked["at_ms"]), report["reason"])
        status, answer = self.call("POST", f"/v1/certificates/{signed.certificate_id}:verify", assess_key, {})
        self.assertEqual((status, answer["state"]), (200, "revoked"))


if __name__ == "__main__":
    unittest.main()
