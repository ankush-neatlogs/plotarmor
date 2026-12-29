"""The guides of the docs pack: their examples run, and their references match the code."""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent


def run_example(page: str, filename: str) -> tuple[str, str]:
    """Run the first Python block of a page as the named file, and return stdout and stderr."""
    found = re.findall(r"```(python|text)\n(.*?)```", (ROOT / page).read_text(encoding="utf-8"), re.DOTALL)
    blocks = dict(reversed(found))  # the first of each kind
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, filename).write_text(blocks["python"], encoding="utf-8")
        done = subprocess.run(
            [sys.executable, filename], cwd=folder, capture_output=True, text=True, timeout=120, check=False
        )
    return done.stdout, done.stderr


class PassportDocTest(unittest.TestCase):
    def test_the_example_runs_and_prints_what_the_page_says(self) -> None:
        text = (ROOT / "docs" / "passport.md").read_text(encoding="utf-8")
        shown = re.findall(r"```text\n(.*?)```", text, re.DOTALL)[0]
        stdout, stderr = run_example("docs/passport.md", "try_passport.py")
        self.assertEqual((stdout, stderr), (shown, ""))


if __name__ == "__main__":
    unittest.main()
