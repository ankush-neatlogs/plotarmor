"""CLI-008: `plotarmor verify` checks a signed certificate of one owner's directory."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import unittest
import warnings
from pathlib import Path
from typing import Any

from plotarmor import certificate, cli
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.cli.records import DirectoryRecords, write_json
from plotarmor.contract import Verdict
from tests import certificate_support
from tests.test_assess import NOT_INSTALLED, without_signatures
from tests.test_cli_records import signed_directory


class VerifyCommandTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.root.cleanup)
        cls.tmp = Path(cls.root.name)
        cls.good, cls.baseline = cls.tmp / "good", cls.tmp / "baseline"
        cls.good_id, cls.good_assessment = signed_directory(cls.good)
        cls.baseline_id, _ = signed_directory(cls.baseline, Verdict.WARN)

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
        # What another test left open is collected at any time, and its warning is no answer of the command.
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors), warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)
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

    def test_a_damaged_revocation_is_exit_1_and_names_the_file_only(self) -> None:
        """tests/test_cli_records.py has every kind of damage."""
        directory = self.copy(self.good, "damaged-revocation")
        certificate.revoke(
            DirectoryRecords(directory), ORGANIZATION, PROJECT, self.good_assessment,
            at_ms=1, actor="a-tester", reason="other project detail",
        )  # fmt: skip
        path = next((directory / "records" / "Revocation").glob("*.json"))
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "project_id": "another"}))
        code, out, err = self.command(str(directory), self.good_id)
        self.assertEqual((code, err), (1, ""))
        self.assertTrue(out.startswith("revocation_unknown: Nobody could say whether it was revoked. "), out)
        self.assertIn(path.name, out)
        self.assertNotIn("other project detail", out)
        with without_signatures():
            code, out, err = self.command(str(directory), self.good_id)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not_checked", err)

    def test_a_revocation_under_another_name_or_half_written_is_exit_1(self) -> None:
        for name, cut, state in (("renamed.txt", 0, "revoked"), ("half.part", 20, "revocation_unknown")):
            with self.subTest(name):
                directory = self.copy(self.good, name)
                certificate.revoke(
                    DirectoryRecords(directory), ORGANIZATION, PROJECT, self.good_assessment,
                    at_ms=1, actor="a-tester", reason="The tool changed.",
                )  # fmt: skip
                path = next((directory / "records" / "Revocation").iterdir())
                whole = path.read_bytes()
                path.unlink()
                path.with_name(name).write_bytes(whole[: len(whole) - cut])
                code, out, err = self.command(str(directory), self.good_id)
                self.assertEqual((code, err), (1, ""))
                self.assertTrue(out.startswith(f"{state}:"), out)

    def test_a_revocation_that_was_deleted_and_a_directory_without_the_index_are_exit_1(self) -> None:
        directory = self.copy(self.good, "deleted")
        certificate.revoke(
            DirectoryRecords(directory), ORGANIZATION, PROJECT, self.good_assessment,
            at_ms=1, actor="a-tester", reason="The tool changed.",
        )  # fmt: skip
        next((directory / "records" / "Revocation").iterdir()).unlink()
        old = self.copy(self.good, "old")
        (old / "revocations.json").unlink()
        for folder in (directory, old):
            with self.subTest(folder.name):
                code, out, err = self.command(str(folder), self.good_id)
                self.assertEqual((code, err), (1, ""))
                self.assertRegex(out, r"(?s)^revocation_unknown: .*revocations\.json.*ssess the version again")

    def test_a_copy_on_another_machine_verifies(self) -> None:
        self.assertEqual(self.command(str(self.copy(self.good, "copy")), self.good_id)[0], 0)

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
