"""The example in docs/shield.md runs from a clean folder and prints what the page says."""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PAGE = Path(__file__).parent.parent / "docs" / "shield.md"


class ExampleTest(unittest.TestCase):
    def test_prints_what_the_page_says(self) -> None:
        found = re.findall(r"```(python|text)\n(.*?)```", PAGE.read_text(encoding="utf-8"), re.DOTALL)
        blocks = dict(reversed(found))  # the first of each kind
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "try_shield.py").write_text(blocks["python"], encoding="utf-8")
            command = [sys.executable, "try_shield.py"]
            first, second = (
                subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=60, check=False)
                for _ in range(2)
            )
        self.assertEqual((first.stdout, first.stderr), (blocks["text"], ""))
        self.assertEqual(second.stdout.splitlines()[-1], "0 refund")


if __name__ == "__main__":
    unittest.main()
