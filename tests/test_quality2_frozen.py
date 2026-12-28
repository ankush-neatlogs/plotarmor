from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "measurements" / "quality2"
IGNORED = {"measurements/quality2/FROZEN.json", "measurements/quality2/result.json"}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Quality2FrozenTest(unittest.TestCase):
    def test_frozen_files_are_unchanged(self):
        frozen = json.loads((PACKAGE / "FROZEN.json").read_text())
        files = frozen["files"]
        actual = set()
        for path in PACKAGE.rglob("*"):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts:
                continue
            relative = path.relative_to(ROOT).as_posix()
            if relative in IGNORED:
                continue
            actual.add(relative)
        self.assertEqual(actual, set(files))
        for relative, digest in sorted(files.items()):
            path = ROOT / relative
            self.assertTrue(path.is_file(), relative)
            self.assertEqual(_sha256(path), digest, relative)


if __name__ == "__main__":
    unittest.main()
