from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from scripts.check_workflow import check_workflow
from scripts.secret_scan import scan_text

ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


class RepositorySecurityTest(unittest.TestCase):
    def test_secret_scanner_catches_a_private_key_and_token_at_runtime(self) -> None:
        private_key = "-----BEGIN " + "PRIVATE KEY-----"
        token = "gh" + "p_" + ("a" * 20)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.txt"
            path.write_text(f"{private_key}\n{token}\n")
            findings = scan_text(path, path.read_text())
        self.assertEqual(len(findings), 2)

    def test_secret_scanner_accepts_synthetic_text(self) -> None:
        self.assertEqual(scan_text(Path("fixture.txt"), "synthetic test data"), [])

    def test_ci_rules_pass_and_unpinned_action_fails(self) -> None:
        workflow = WORKFLOW.read_text()
        self.assertEqual(check_workflow(WORKFLOW, workflow), [])
        broken = workflow.replace("actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683", "actions/checkout@main")
        self.assertTrue(check_workflow(WORKFLOW, broken))

    def test_ci_is_read_only_and_pins_actions(self) -> None:
        workflow = WORKFLOW.read_text()
        self.assertRegex(workflow, r"permissions:\s*\n\s+contents: read")
        self.assertNotIn("pull_request_target", workflow)
        self.assertNotIn("secrets.", workflow)
        uses = re.findall(r"^\s+uses:\s*([^\s]+)", workflow, re.MULTILINE)
        self.assertGreaterEqual(len(uses), 3)
        for action in uses:
            self.assertRegex(action, r"@[0-9a-f]{40}$", action)

    def test_ci_matrix_and_browser_checks(self) -> None:
        workflow = WORKFLOW.read_text()
        self.assertIn('"3.11", "3.13", "3.14"', workflow)
        self.assertIn("|| '[\"3.13\"]'", workflow)
        self.assertIn("cancel-in-progress: true", workflow)
        self.assertIn("sudo apt-get install --no-install-recommends -y chromium", workflow)
        self.assertIn("scripts/check.sh", workflow)
        self.assertIn("Postgres", workflow)
        self.assertIn("TypeScript", workflow)

    def test_no_codeowners_for_one_owner_repository(self) -> None:
        self.assertFalse((ROOT / ".github" / "CODEOWNERS").exists())
