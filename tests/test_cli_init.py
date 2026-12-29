"""CLI-002: what `plotarmor init` writes works as it is: tested, certified, run in production and compared."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
FILE = "plotarmor_agent.py"


class InitTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def run_in_folder(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        """As a person does, in a folder of their own."""
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        return subprocess.run(
            [sys.executable, *arguments], cwd=self.folder, env=env, capture_output=True, text=True, timeout=300
        )

    def plotarmor(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return self.run_in_folder("-m", "plotarmor", *arguments)

    def test_the_file_works_as_it_is_from_the_first_failure_to_production(self) -> None:
        made = self.plotarmor("init")
        self.assertEqual((made.returncode, made.stderr), (0, ""))
        self.assertIn(f"assess {FILE} --guard", made.stdout)
        self.assertEqual([path.name for path in self.folder.iterdir()], [FILE])

        blocked = self.plotarmor("assess", FILE, "--repeats", "2")
        self.assertEqual(blocked.returncode, 1, blocked.stderr)
        self.assertRegex(blocked.stdout, r"^BLOCK: my-agent, version 1, .*\n\d+ writes were asked for in \d+ runs, and \d+ happened: ")
        self.assertNotIn("What to add", blocked.stdout, "the file leaves nothing open")

        passed = self.plotarmor("assess", FILE, "--repeats", "2", "--guard", "--key", "key.pem", "--dir", "tested")
        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
        self.assertTrue(passed.stdout.startswith("PASS: my-agent, version 1 with PlotArmor's guard"), passed.stdout)
        self.assertIn(", signed, for 90 days.", passed.stdout)

        self.switch_to_production()
        live = self.run_in_folder(FILE)
        self.assertEqual(live.returncode, 0, live.stderr)
        drift = self.plotarmor("drift", "tested", "events.db")
        self.assertEqual(drift.returncode, 0, drift.stdout + drift.stderr)
        self.assertTrue(drift.stdout.startswith("PASS: my-agent, version 1, is what was tested."), drift.stdout)

    def switch_to_production(self) -> None:
        """What the comment in the file says: one line in place of the one above it."""
        lines = (self.folder / FILE).read_text(encoding="utf-8").splitlines(keepends=True)
        (local,) = [i for i, line in enumerate(lines) if line.startswith("armor = Armor.local(")]
        (production,) = [i for i, line in enumerate(lines) if line.startswith("# armor = Armor(")]
        lines[local], lines[production] = "", lines[production].removeprefix("# ")
        (self.folder / FILE).write_text("".join(lines), encoding="utf-8")

    def test_it_never_replaces_anything(self) -> None:
        (self.folder / FILE).write_text("mine", encoding="utf-8")
        (self.folder / "link.py").symlink_to("not-there.py")
        for name in (FILE, "link.py"):
            with self.subTest(name):
                done = self.plotarmor("init", name)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn("is there already, and nothing was changed", done.stderr)
        self.assertEqual((self.folder / FILE).read_text(encoding="utf-8"), "mine")
        self.assertFalse((self.folder / "not-there.py").exists())

    def test_a_name_that_cannot_be_used(self) -> None:
        for name, why in (("agent.txt", "a Python file"), ("my-agent.py", "a Python file"), ("none/agent.py", "No such file")):
            with self.subTest(name):
                done = self.plotarmor("init", name)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn(why, done.stderr)
                self.assertEqual(done.stderr.count("\n"), 1, done.stderr)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_another_name_stands_in_the_file(self) -> None:
        self.assertEqual(self.plotarmor("init", "shop.py").returncode, 0)
        text = (self.folder / "shop.py").read_text(encoding="utf-8")
        self.assertIn("plotarmor assess shop.py --guard", text)
        self.assertNotIn("FILE", text)
        compile(text, "shop.py", "exec")


if __name__ == "__main__":
    unittest.main()
