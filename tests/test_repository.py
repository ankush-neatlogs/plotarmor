from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from scripts.secret_scan import scan_text

ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


class RepositorySecurityTest(unittest.TestCase):
    def test_secret_scanner_catches_a_private_key_and_token(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.txt"
            path.write_text("-----BEGIN PRIVATE KEY-----\nghp_abcdefghijklmnopqrstuvwxyz012345\n")
            findings = scan_text(path, path.read_text())
        self.assertEqual(len(findings), 2)

    def test_ci_is_read_only_and_pins_actions(self) -> None:
        workflow = WORKFLOW.read_text()
        self.assertRegex(workflow, r"permissions:\s*\n\s+contents: read")
        self.assertNotIn("pull_request_target", workflow)
        uses = re.findall(r"^\s+uses:\s*([^\s]+)", workflow, re.MULTILINE)
        self.assertGreaterEqual(len(uses), 2)
        for action in uses:
            self.assertRegex(action, r"@[0-9a-f]{40}$", action)

    def test_ci_runs_browser_tests_and_cancels_stale_runs(self) -> None:
        workflow = WORKFLOW.read_text()
        self.assertIn("cancel-in-progress: true", workflow)
        self.assertIn("command -v google-chrome || command -v chromium", workflow)
        self.assertIn("scripts/check.sh", workflow)

    def test_no_codeowners_for_one_owner_repository(self) -> None:
        self.assertFalse((ROOT / ".github" / "CODEOWNERS").exists())
