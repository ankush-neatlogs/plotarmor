"""The evidence bundle: whatever is changed in it is found, with nothing but the issuer's keys."""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from plotarmor import certificate as c
from plotarmor import schema as s
from plotarmor.contract import Verdict, canonical_json
from plotarmor.schema import VerificationState as V
from tests.certificate_support import DAY, ORG, PROJECT, START, Project, key

b = c.bundle
NOW = START + 2 * DAY
KEYS = c.KeyList((key().public,))
NONE = c.Revocations(ORG, PROJECT, NOW, project_wide=True)


class BundleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project()
        self.signed = self.project.sign(self.project.certificate(), key())
        self.files = b.build(self.signed, self.project.evidence(), key())

    def check(self, files: dict[str, bytes]) -> b.BundleCheck:
        found = b.check(files, KEYS, NOW, NONE)
        self.assertEqual(found.certified, not found.problems and found.verdict is Verdict.PASS)
        return found

    def test_a_good_bundle_is_certified_without_any_store(self) -> None:
        found = self.check(self.files)
        self.assertEqual((found.verification.state, found.verdict, found.problems), (V.VALID, Verdict.PASS, ()))
        names = sorted(name.split("/")[0] for name in self.files)
        self.assertEqual(names.count("events"), 2)
        self.assertEqual(names.count("records"), 5)

    def test_a_change_of_any_byte_in_any_file_is_found(self) -> None:
        for name, data in self.files.items():
            for i in range(0, len(data), 3 if name == b.MANIFEST else 101):
                changed = data[:i] + bytes([data[i] ^ 1]) + data[i + 1 :]
                found = self.check({**self.files, name: changed})
                self.assertTrue(found.problems, f"{name} byte {i}")

    def test_without_the_package_for_signatures_it_says_so_and_certifies_nothing(self) -> None:
        with mock.patch.object(sys.modules["plotarmor.certificate.sign"], "ed25519", side_effect=c.SigningNotInstalled):
            found = self.check(self.files)
        self.assertEqual((found.verification.state, found.certified), (V.NOT_CHECKED, False))
        self.assertIn("the signature was not checked", found.problems[0])

    def test_it_is_where_the_guide_says(self) -> None:
        self.assertEqual(c.bundle.build(self.signed, self.project.evidence(), key()), self.files)

    def test_a_missing_an_extra_and_a_swapped_file(self) -> None:
        for name in self.files:
            with self.subTest(without=name):
                left = {other: data for other, data in self.files.items() if other != name}
                self.assertTrue(self.check(left).problems)
        self.assertTrue(self.check({**self.files, "events/more.jsonl": b"{}"}).problems)
        first, second = [name for name in self.files if name.startswith("events/")]
        swapped = {**self.files, first: self.files[second], second: self.files[first]}
        self.assertTrue(self.check(swapped).problems)

    def test_evidence_that_was_changed_by_somebody_with_the_key_still_ends_the_pass(self) -> None:
        """The manifest is signed again, so only the references of the certificate can tell."""
        name = next(name for name in self.files if name.startswith("events/"))
        files = {**self.files, name: self.files[name].replace(b'"completed"', b'"cancelled"')}
        hashes = {n: b._sha(data) for n, data in files.items() if n != b.MANIFEST}
        payload = canonical_json(b.Manifest(hashes[b.CERTIFICATE], hashes).to_dict())
        signature = base64.b64encode(key().sign(payload.encode())).decode()
        made = {"algorithm": "ed25519", "key_id": key().key_id, "payload": payload, "signature": signature}
        found = self.check({**files, b.MANIFEST: canonical_json(made).encode()})
        self.assertIs(found.verification.state, V.VALID, "the certificate itself is untouched")
        self.assertIs(found.verdict, Verdict.BLOCK)
        self.assertFalse(found.sound)

    def test_other_keys_states_and_baselines(self) -> None:
        self.assertFalse(b.check(self.files, c.KeyList((key(2).public,)), NOW, NONE).certified)
        self.assertFalse(b.check(self.files, KEYS, NOW, None).certified)
        self.assertFalse(b.check(self.files, KEYS, NOW + 400 * DAY, NONE).certified)
        warned = self.project.sign(self.project.certificate(Verdict.WARN), key())
        found = b.check(b.build(warned, self.project.evidence(), key()), KEYS, NOW, NONE)
        self.assertTrue(found.sound)
        self.assertFalse(found.certified)

    def test_a_bundle_with_a_gap_is_not_made(self) -> None:
        del self.project.events.rows[ORG, PROJECT, "run-1", 7]
        with self.assertRaisesRegex(s.ContractError, "not stored"):
            b.build(self.signed, self.project.evidence(), key())

    def test_directory_and_zip_hold_the_same(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path, packed = Path(folder, "bundle"), Path(folder, "bundle.zip")
            b.write_directory(self.files, path)
            b.write_zip(self.files, packed)
            self.assertEqual(b.read(path), self.files)
            self.assertEqual(b.read(packed), self.files)
            self.assertEqual(b.pack(self.files), packed.read_bytes())
            with zipfile.ZipFile(packed) as archive:
                self.assertIsNone(archive.testzip())
            with self.assertRaises(FileExistsError):
                b.write_directory(self.files, path)
            with self.assertRaises(FileExistsError):
                b.write_zip(self.files, packed)
            Path(path, "more.txt").write_text("x")
            self.assertTrue(self.check(b.read(path)).problems)
            Path(path, "more.txt").unlink()
            Path(path, "link").symlink_to("/etc/hosts")
            with self.assertRaisesRegex(s.ContractError, "is a link"):
                b.read(path)

    def test_a_change_of_any_byte_of_the_zip_is_found(self) -> None:
        data = b.pack(self.files)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "bundle.zip")
            # All of the structure at the end, and a part of the contents.
            tail = data.index(b"PK\x01\x02")
            for i in [*range(200), *range(200, tail, 1501), *range(tail, len(data))]:
                path.write_bytes(data[:i] + bytes([data[i] ^ 1]) + data[i + 1 :])
                try:
                    problems = self.check(b.read(path)).problems
                except s.ContractError:
                    continue
                self.assertTrue(problems, f"byte {i}")

    def test_a_zip_from_elsewhere_is_refused_without_unpacking_it(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "bundle.zip")
            for name, data in {"../outside.json": b"{}", "bomb.json": b"0" * 10_000_000}.items():
                out = io.BytesIO()
                with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr(name, data)
                path.write_bytes(out.getvalue())
                with self.assertRaisesRegex(s.ContractError, "not the zip that PlotArmor wrote"):
                    b.read(path)
            path.write_bytes(b"nothing")
            with self.assertRaisesRegex(s.ContractError, "not a zip file"):
                b.read(path)

    def test_an_id_cannot_choose_a_file_name(self) -> None:
        for name in self.files:
            self.assertRegex(name, r"^(certificate\.json|report\.md|manifest\.json|(events|records)/[a-z0-9_-]+\.jsonl?)$")

    def test_the_format_can_be_read_with_json_and_a_hash_alone(self) -> None:
        manifest = json.loads(json.loads(self.files["manifest.json"])["payload"])
        self.assertEqual(set(manifest["files"]), set(self.files) - {"manifest.json"})
        signed = json.loads(self.files["certificate.json"])
        self.assertEqual(json.loads(signed["payload"])["kind"], "certificate")


if __name__ == "__main__":
    unittest.main()
