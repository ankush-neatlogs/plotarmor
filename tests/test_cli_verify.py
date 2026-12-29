"""CLI-008: `plotarmor verify` checks a signed certificate of one owner's directory."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor import certificate, cli
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.cli.records import DirectoryEvents, DirectoryRecords, write_json
from plotarmor.contract import Verdict
from plotarmor.schema import Revocation
from tests import certificate_support
from tests.test_assess import NOT_INSTALLED, without_signatures


def signed_directory(parent: Path, name: str, verdict: Verdict = Verdict.PASS) -> tuple[Path, str, str]:
    """A synthetic signed certificate and all its evidence, stored as files in one directory."""
    folder = parent / name
    now = time.time_ns() // 1_000_000
    with mock.patch.multiple(certificate_support, ORG=ORGANIZATION, PROJECT=PROJECT):
        project = certificate_support.Project()
        made = project.certificate(verdict, created_at_ms=now)
        key = certificate_support.key()
        signed = project.sign(made, key)
        project.store(made.assessment)
        records, events = DirectoryRecords(folder), DirectoryEvents(folder)
        for record in project.records.rows.values():
            records.put(ORGANIZATION, PROJECT, record)
        runs: dict[str, list[Any]] = {}
        for (_org, _project, run_id, _seq), event in project.events.rows.items():
            runs.setdefault(run_id, []).append(event)
        for rows in runs.values():
            events.keep(sorted(rows, key=lambda event: event.seq))
        records.put(ORGANIZATION, PROJECT, signed)
        write_json(folder / "keys.json", certificate.KeyList((key.public,)).to_dict())
    return folder, signed.certificate_id, made.assessment.assessment_id


class VerifyCommandTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.root.cleanup)
        cls.tmp = Path(cls.root.name)
        cls.good, cls.good_id, cls.good_assessment = signed_directory(cls.tmp, "good")
        cls.baseline, cls.baseline_id, _ = signed_directory(cls.tmp, "baseline", Verdict.WARN)

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def copy(self, source: Path, name: str) -> Path:
        target = self.folder / name
        shutil.copytree(source, target)
        return target

    def command(self, *arguments: str) -> tuple[int, str, str]:
        out, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
            try:
                code: Any = cli.main(["verify", *arguments])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), errors.getvalue()

    def test_a_valid_certificate_prints_valid_and_exits_0(self) -> None:
        code, out, err = self.command(str(self.good), self.good_id)
        self.assertEqual((code, out, err), (0, "valid: The certificate is valid.\n", ""))

    def test_a_baseline_is_not_certified_and_keeps_its_state(self) -> None:
        code, out, err = self.command(str(self.baseline), self.baseline_id)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, "not_certified: Not certified. It is a baseline from an assessment with WARN.\n")

    def test_other_answers_keep_their_state_and_exit_1(self) -> None:
        unknown = self.copy(self.good, "unknown")
        (unknown / "keys.json").write_text(
            json.dumps(certificate.KeyList((certificate_support.key(2).public,)).to_dict()), encoding="utf-8"
        )
        revoked = self.copy(self.good, "revoked")
        certificate.revoke(
            DirectoryRecords(revoked), ORGANIZATION, PROJECT, self.good_assessment,
            at_ms=1, actor="a-tester", reason="The tool changed.",
        )  # fmt: skip
        forged = self.copy(self.good, "forged")
        path = next((forged / "records" / "UnverifiedCertificate").glob("*.json"))
        text = path.read_text(encoding="utf-8")
        signature = json.loads(text)["signature"]
        other = ("A" if signature[0] != "A" else "B") + signature[1:]
        path.write_text(text.replace(signature, other), encoding="utf-8")
        corrupt = self.copy(self.good, "corrupt")
        next((corrupt / "records" / "UnverifiedCertificate").glob("*.json")).write_text("{}", encoding="utf-8")
        no_keys = self.copy(self.good, "no-keys")
        (no_keys / "keys.json").unlink()
        cases = [
            ("unknown_key", unknown, "It was signed with a key that is not in your list of keys."),
            ("revoked", revoked, "It was revoked: The tool changed."),
            ("invalid", forged, "It is not what was signed: the content or the signature was changed."),
            ("invalid", corrupt, "The file of the certificate was changed and cannot be read."),
            ("unknown_key", no_keys, "It was signed with a key that is not in your list of keys."),
        ]
        for state, directory, reason in cases:
            with self.subTest(state=state, directory=directory.name):
                code, out, err = self.command(str(directory), self.good_id)
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(out, f"{state}: {reason}\n")

    def test_an_unreadable_revocation_is_not_valid(self) -> None:
        directory = self.copy(self.good, "unreadable-revocation")
        certificate.revoke(
            DirectoryRecords(directory), ORGANIZATION, PROJECT, self.good_assessment,
            at_ms=1, actor="a-tester", reason="The tool changed.",
        )  # fmt: skip
        next((directory / "records" / "Revocation").glob("*.json")).write_text("{}", encoding="utf-8")
        code, out, err = self.command(str(directory), self.good_id)
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(
            out,
            "revocation_unknown: A revocation record cannot be read, so nobody can say whether it was revoked.\n",
        )
        with without_signatures():
            code, out, err = self.command(str(directory), self.good_id)
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(
            out,
            "revocation_unknown: A revocation record cannot be read, so nobody can say whether it was revoked.\n",
        )

    def test_a_misplaced_revocation_never_counts_as_no_revocation(self) -> None:
        directory = self.copy(self.good, "misplaced-revocation")
        certificate.revoke(
            DirectoryRecords(directory),
            ORGANIZATION,
            PROJECT,
            self.good_assessment,
            at_ms=1,
            actor="a-tester",
            reason="other project detail",
        )
        path = next((directory / "records" / "Revocation").glob("*.json"))
        original = json.loads(path.read_text())
        for field in ("org_id", "project_id", "assessment_id"):
            with self.subTest(field=field):
                path.write_text(json.dumps({**original, field: "another"}))
                code, out, err = self.command(str(directory), self.good_id)
                self.assertEqual((code, err), (1, ""))
                self.assertTrue(out.startswith("revocation_unknown:"), out)
                self.assertNotIn("other project detail", out)

    def test_a_revocation_under_another_name_or_behind_a_dead_link_is_never_valid(self) -> None:
        def renamed(folder: Path, file: Path) -> None:
            file.rename(folder / "renamed.json")

        def renamed_and_unreadable(folder: Path, file: Path) -> None:
            file.unlink()
            (folder / "renamed.json").write_text("{}", encoding="utf-8")

        def dead_file(folder: Path, file: Path) -> None:
            file.unlink()
            file.symlink_to(folder / "not-there.json")

        def dead_folder(folder: Path, file: Path) -> None:
            shutil.rmtree(folder)
            folder.symlink_to(folder.parent / "not-there")

        for change, state in (
            (renamed, "revoked"), (renamed_and_unreadable, "revocation_unknown"),
            (dead_file, "revocation_unknown"), (dead_folder, "revocation_unknown"),
        ):  # fmt: skip
            with self.subTest(change=change.__name__):
                directory = self.copy(self.good, change.__name__)
                certificate.revoke(
                    DirectoryRecords(directory), ORGANIZATION, PROJECT, self.good_assessment,
                    at_ms=1, actor="a-tester", reason="The tool changed.",
                )  # fmt: skip
                folder = directory / "records" / "Revocation"
                change(folder, next(folder.glob("*.json")))
                code, out, err = self.command(str(directory), self.good_id)
                self.assertEqual((code, err), (1, ""))
                self.assertTrue(out.startswith(f"{state}:"), out)

    def test_a_revocation_folder_that_cannot_be_read_is_exit_2(self) -> None:
        directory = self.copy(self.good, "no-folder")
        (directory / "records" / "Revocation").write_text("not a folder", encoding="utf-8")
        code, out, err = self.command(str(directory), self.good_id)
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith("plotarmor: verify: "), err)

    def test_the_revocation_of_another_certificate_does_not_matter(self) -> None:
        directory = self.copy(self.good, "other-revoked")
        other = Revocation(ORGANIZATION, PROJECT, "assessment-other", "certificate-other", 1, "a-tester", "Old.")
        DirectoryRecords(directory).put(ORGANIZATION, PROJECT, other)
        code, out, err = self.command(str(directory), self.good_id)
        self.assertEqual((code, out, err), (0, "valid: The certificate is valid.\n", ""))

    def test_missing_evidence_is_never_valid(self) -> None:
        for name, missing in (("no-record", "record"), ("no-events", "event")):
            with self.subTest(missing=missing):
                directory = self.copy(self.good, name)
                if missing == "record":
                    next((directory / "records" / "ClaimReport").glob("*.json")).unlink()
                else:
                    next((directory / "events").glob("*.jsonl")).unlink()
                code, out, err = self.command(str(directory), self.good_id)
                self.assertEqual((code, err), (1, ""))
                self.assertTrue(
                    out.startswith("invalid: The signature is good, but the evidence in this directory is not whole:"),
                    out,
                )

    def test_only_keys_inside_the_named_directory_are_used(self) -> None:
        directory = self.copy(self.good, "no-keys")
        (directory / "keys.json").unlink()
        write_json(self.folder / "keys.json", certificate.KeyList((certificate_support.key().public,)).to_dict())
        code, out, err = self.command(str(directory), self.good_id)
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(out, "unknown_key: It was signed with a key that is not in your list of keys.\n")

    def test_a_missing_certificate_or_directory_is_exit_2(self) -> None:
        cases = [
            ((str(self.good), "certificate-none"), "there is no certificate certificate-none"),
            ((str(self.baseline), self.good_id), f"there is no certificate {self.good_id}"),
            ((str(self.folder / "absent"), self.good_id), "no such directory"),
        ]
        for arguments, text in cases:
            with self.subTest(arguments=arguments):
                code, out, err = self.command(*arguments)
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(err.count("\n"), 1, err)
                self.assertTrue(err.startswith("plotarmor: verify: "), err)
                self.assertIn(text, err)
                self.assertNotIn("Traceback", err)
        code, out, err = self.command(str(self.good))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("usage:", err)

    def test_without_the_sign_extra_it_says_not_checked_and_how_to_install(self) -> None:
        with without_signatures():
            code, out, err = self.command(str(self.good), self.good_id)
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err.count("\n"), 1, err)
        self.assertIn("plotarmor: verify: not_checked: ", err)
        self.assertIn(NOT_INSTALLED, err)
        self.assertIn("uv pip install -e '.[sign]'", err)

    def test_a_revoked_certificate_is_still_revoked_without_the_sign_extra(self) -> None:
        directory = self.copy(self.good, "revoked-unchecked")
        certificate.revoke(
            DirectoryRecords(directory), ORGANIZATION, PROJECT, self.good_assessment,
            at_ms=1, actor="a-tester", reason="The tool changed.",
        )  # fmt: skip
        with without_signatures():
            code, out, err = self.command(str(directory), self.good_id)
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(out, "revoked: It was revoked: The tool changed.\n")


if __name__ == "__main__":
    unittest.main()
