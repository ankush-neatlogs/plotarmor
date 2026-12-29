"""The published development table must reproduce offline from the named evidence."""

from __future__ import annotations

import re
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts.benchmark_numbers import table

ROOT = Path(__file__).resolve().parents[1]


class BenchmarkNumbersTest(unittest.TestCase):
    def test_published_table_matches_saved_evidence(self) -> None:
        page = (ROOT / "docs/benchmark-numbers.md").read_text(encoding="utf-8")
        rows = [line for line in page.splitlines() if line.startswith("|")]
        self.assertEqual(rows, table(ROOT).splitlines())
        anchors = {name.lower().replace(" ", "-") for name in re.findall(r"^### (.+)$", page, re.MULTILINE)}
        for line in rows[2:]:
            with self.subTest(row=line):
                *fields, source = line.strip("|").split("|")
                self.assertEqual(len(fields), 5)
                self.assertTrue(all(field.strip() for field in fields))
                self.assertIn(source.split("(#")[-1].strip().removesuffix(")"), anchors)

    def test_a_duplicate_cannot_stand_in_for_a_missing_pair(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = Path("measurements/saferetry/results")
            shutil.copytree(ROOT / path, root / path)
            guard = root / path / "deepseek-1214-guard-v1.jsonl"
            lines = guard.read_text(encoding="utf-8").splitlines()
            lines[1] = lines[2]
            guard.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "deepseek-1214"):
                table(root)
