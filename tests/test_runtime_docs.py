"""The examples in docs/wrapping-tools.md run from top to bottom and print what the page says."""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PAGE = Path(__file__).parent.parent / "docs" / "wrapping-tools.md"


class DocsTest(unittest.TestCase):
    def test_the_examples_run(self) -> None:
        code = "\n".join(re.findall(r"```python\n(.*?)```", PAGE.read_text(encoding="utf-8"), re.DOTALL))
        with tempfile.TemporaryDirectory() as directory:
            done = subprocess.run(
                [sys.executable, "-c", code], cwd=directory, capture_output=True, text=True, timeout=60
            )
            self.assertEqual(done.stderr, "")
        self.assertEqual(done.returncode, 0, done.stderr)
        expected = ["1 run_started", "2 tool_call", "3 tool_result", "4 message", "5 run_ended", "met"]
        self.assertEqual(done.stdout.splitlines(), expected, done.stderr)


if __name__ == "__main__":
    unittest.main()
