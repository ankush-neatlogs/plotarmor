"""A record in a directory that cannot be read is not the same as one that is not there."""

from __future__ import annotations

import json
import shutil
import tempfile
import time
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor import certificate
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.cli import assess, show
from plotarmor.cli.records import DirectoryEvents, DirectoryRecords, Unreadable, write_json
from plotarmor.contract import Label, Verdict
from plotarmor.schema import Assessment, ClaimReport, Revocation, UnverifiedCertificate
from tests import certificate_support
from tests.test_passport import receipt

SCOPE = (ORGANIZATION, PROJECT)


def signed_directory(folder: Path, verdict: Verdict = Verdict.PASS) -> tuple[str, str]:
    """A synthetic signed certificate and all its evidence, as files. Returns the ids of the certificate and
    of its assessment."""
    with mock.patch.multiple(certificate_support, ORG=ORGANIZATION, PROJECT=PROJECT):
        project = certificate_support.Project()
        made = project.certificate(verdict, created_at_ms=time.time_ns() // 1_000_000)
        key = certificate_support.key()
        signed = project.sign(made, key)
        project.store(made.assessment)
    records, events = DirectoryRecords(folder), DirectoryEvents(folder)
    for record in (*project.records.rows.values(), signed):
        records.put(*SCOPE, record)
    runs: dict[str, list[Any]] = {}
    for (_org, _project, run_id, _seq), event in sorted(project.events.rows.items()):
        runs.setdefault(run_id, []).append(event)
    for rows in runs.values():
        events.keep(rows)
    write_json(folder / "keys.json", certificate.KeyList((key.public,)).to_dict())
    return signed.certificate_id, made.assessment.assessment_id


def rewritten(**changes: Any) -> Callable[[Path], None]:
    return lambda file: write_json(file, {**json.loads(file.read_text(encoding="utf-8")), **changes})


def _renamed_and_damaged(file: Path) -> None:
    file.unlink()
    (file.parent / "other.json").write_text("{}", encoding="utf-8")


def _renamed(name: str) -> Callable[[Path], None]:
    def change(file: Path) -> None:
        file.rename(file.parent / name)

    return change


def _half_written(file: Path) -> None:
    """Our own writer was stopped before it put the file in its place."""
    file.with_suffix(".part").write_bytes(file.read_bytes()[:-20])
    file.unlink()


def _in_a_subfolder(file: Path) -> None:
    (file.parent / "old").mkdir()
    file.rename(file.parent / "old" / file.name)


def _dead_link(file: Path) -> None:
    file.unlink()
    file.symlink_to(file.parent / "not-there")


def _dead_folder(file: Path) -> None:
    shutil.rmtree(file.parent)
    file.parent.symlink_to(file.parent.parent / "not-there")


def _folder_is_a_file(file: Path) -> None:
    shutil.rmtree(file.parent)
    file.parent.write_text("x", encoding="utf-8")


def _file_is_a_folder(file: Path) -> None:
    file.unlink()
    file.mkdir()


# What can have happened to the file of a revocation, short of being deleted.
DAMAGE: dict[str, Callable[[Path], None]] = {
    "empty": lambda file: file.write_bytes(b"") and None,
    "cut": lambda file: file.write_bytes(file.read_bytes()[:-20]) and None,
    "not text": lambda file: file.write_bytes(b"\xff\xfe\x00") and None,
    "another shape": lambda file: file.write_text("{}", encoding="utf-8") and None,
    "a later version": rewritten(schema_version="plotarmor.revocation/v2"),
    "another organization": rewritten(org_id="another"),
    "another project": rewritten(project_id="another"),
    "another assessment": rewritten(assessment_id="another"),
    "renamed and damaged": _renamed_and_damaged,
    "half written": _half_written,
    "in a subfolder": _in_a_subfolder,
    "a dead link": _dead_link,
    "the folder is a dead link": _dead_folder,
    "the folder is a file": _folder_is_a_file,
    "the file is a folder": _file_is_a_folder,
}


class SignedCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "signed"
        self.certificate_id, self.assessment_id = signed_directory(self.folder)
        self.records = DirectoryRecords(self.folder)

    def revoke(self) -> Path:
        certificate.revoke(self.records, *SCOPE, self.assessment_id, at_ms=1, actor="ana", reason="Wrong tool.")
        (file,) = (self.folder / "records" / "Revocation").iterdir()
        return file

    def state(self) -> str:
        """As the command line and the web page ask."""
        answer = assess.verify(self.folder, self.certificate_id)
        assert answer is not None
        served = show.Shown(self.folder).answer("POST", f"/v1/certificates/{self.certificate_id}:verify", {})
        self.assertEqual(answer.state.value, served["state"])
        return answer.state.value

    def restore(self) -> None:
        folder = self.folder / "records" / "Revocation"
        if folder.is_dir() and not folder.is_symlink():
            shutil.rmtree(folder)
        else:
            folder.unlink(missing_ok=True)
        self.assertEqual(self.state(), "valid")


class RevocationTest(SignedCase):
    def test_a_revocation_that_cannot_be_read_is_never_a_valid_certificate(self) -> None:
        self.assertEqual(self.state(), "valid")
        for what, damage in DAMAGE.items():
            with self.subTest(what):
                self.restore()
                file = self.revoke()
                self.assertEqual(self.state(), "revoked")
                damage(file)
                self.assertEqual(self.state(), "revocation_unknown")
                self.assertIsNone(certificate.revocations_of(self.records, *SCOPE, self.assessment_id, 1))

    def test_a_revocation_counts_under_any_file_name(self) -> None:
        for name in ("other.json", "other.txt", "no-suffix", ".hidden", "ds_store"):
            with self.subTest(name):
                self.restore()
                _renamed(name)(self.revoke())
                self.assertEqual(self.state(), "revoked")

    def test_only_the_file_that_macos_makes_is_left_out(self) -> None:
        self.revoke().unlink()
        folder = self.folder / "records" / "Revocation"
        (folder / ".DS_Store").write_bytes(b"\x00Bud1")
        self.assertEqual(self.state(), "valid")
        (folder / "notes.txt").write_text("why we revoked it", encoding="utf-8")
        self.assertEqual(self.state(), "revocation_unknown")

    def test_the_revocation_of_another_assessment_does_not_matter(self) -> None:
        self.records.put(*SCOPE, Revocation(*SCOPE, "assessment-other", None, 1, "ana", "Old."))
        self.assertEqual(self.state(), "valid")

    def test_revoking_over_a_damaged_revocation_is_an_error(self) -> None:
        self.revoke().write_text("{}", encoding="utf-8")
        with self.assertRaises(Unreadable):
            self.revoke()


class ReaderTest(SignedCase):
    def test_absent_is_none_and_damaged_is_an_error(self) -> None:
        self.assertIsNone(self.records.get(*SCOPE, Assessment, "assessment-none"))
        self.assertIsNone(assess.load(self.folder, "assessment-none"))
        self.assertEqual(self.records.list(*SCOPE, Revocation).records, ())
        self.assertEqual(len(self.records.list(*SCOPE, Assessment).records), 1)
        (file,) = (self.folder / "records" / "Assessment").iterdir()
        whole = file.read_bytes()
        for what, damage in {"cut": DAMAGE["cut"], "a dead link": _dead_link, "a folder": _file_is_a_folder}.items():
            with self.subTest(what):
                damage(file)
                for read in (
                    lambda: self.records.get(*SCOPE, Assessment, self.assessment_id),
                    lambda: self.records.list(*SCOPE, Assessment),
                    lambda: assess.load(self.folder, self.assessment_id),
                ):
                    with self.assertRaisesRegex(Unreadable, file.name):
                        read()
                file.rmdir() if file.is_dir() else file.unlink()
                file.write_bytes(whole)

    def test_a_file_with_another_record_than_its_name_says(self) -> None:
        (file,) = (self.folder / "records" / "Assessment").iterdir()
        rewritten(assessment_id="assessment-other")(file)
        with self.assertRaisesRegex(Unreadable, "another record"):
            self.records.get(*SCOPE, Assessment, self.assessment_id)

    def test_the_events_of_a_run(self) -> None:
        run_id = self.records.list(*SCOPE, Assessment).records[0].run_ids[0]
        path = DirectoryEvents(self.folder).path(run_id)
        self.assertTrue(DirectoryEvents(self.folder).read(*SCOPE, run_id))
        path.write_bytes(path.read_bytes()[:-20])
        with self.assertRaisesRegex(Unreadable, path.name):
            DirectoryEvents(self.folder).read(*SCOPE, run_id)
        self.assertEqual(self.state(), "invalid")
        path.unlink()
        self.assertEqual(DirectoryEvents(self.folder).read(*SCOPE, run_id), [])
        self.assertEqual(self.state(), "invalid")

    def test_damaged_evidence_leaves_its_check_open_and_the_report_readable(self) -> None:
        for file in (self.folder / "records" / "ClaimReport").iterdir():
            file.write_text("{}", encoding="utf-8")
        self.assertEqual(self.state(), "invalid")
        done = assess.load(self.folder, self.assessment_id)
        assert done is not None
        self.assertIs(done.assessment.verdict, Verdict.BLOCK)
        self.assertIsNone(done.certificate)

    def test_a_run_shows_only_the_receipts_of_its_own_project_and_all_of_them(self) -> None:
        run_id = self.records.every(*SCOPE, Assessment)[0].run_ids[0]
        mine = replace(receipt(), org_id=ORGANIZATION, project_id=PROJECT, run_id=run_id, label=Label.UNPROVEN, evidence=())
        for n in range(201):
            self.records.put(*SCOPE, replace(mine, receipt_id=f"receipt-{n}"))
        for n, other in enumerate(((ORGANIZATION, "another"), ("another", PROJECT))):
            org_id, project_id = other
            self.records.put(*other, replace(mine, receipt_id=f"foreign-{n}", org_id=org_id, project_id=project_id))
        found, cursor = [], "0"
        while cursor is not None:
            page = show.Shown(self.folder).answer("GET", f"/v1/runs/{run_id}/receipts", {"cursor": cursor, "limit": "200"})
            found, cursor = [*found, *(item["receipt_id"] for item in page["records"])], page["next_cursor"]
        self.assertEqual(sorted(found), sorted(f"receipt-{n}" for n in range(201)))

    def test_a_list_holds_only_the_project_that_asks(self) -> None:
        for kind in (Assessment, ClaimReport, UnverifiedCertificate):
            self.assertTrue(self.records.list(*SCOPE, kind).records, kind)
            for other in ((ORGANIZATION, "another"), ("another", PROJECT)):
                self.assertEqual(self.records.list(*other, kind).records, (), kind)


if __name__ == "__main__":
    unittest.main()
