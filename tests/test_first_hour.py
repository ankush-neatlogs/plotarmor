"""DOC-002, JURY-001: a new user follows the README, the quickstart or the demo script, word for word, in
a clean folder.

Every block of commands runs in a shell, every program is saved under the name that the page gives it,
and every output that a page shows is compared with the real one. A line `[...]` stands for lines that
the page leaves out. Only the clone comes from this checkout and not from GitHub: a small `gh` in the
PATH does that, and the command stays as it is.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
SERVE = re.compile(r"\.venv/bin/plotarmor (serve|show|.*--serve)\b")
CUT = "[...]\n"
BLOCK = re.compile(r"(?P<before>[^\n]*)\n\n```(?P<kind>\w+)\n(?P<text>.*?)```", re.DOTALL)


@unittest.skipUnless(shutil.which("uv") and shutil.which("git"), "needs uv and git, as the pages say")
class FirstHourTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        origin = self.home / "github" / "plotarmor.git"
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT, check=True, capture_output=True, text=True,
        ).stdout  # fmt: skip
        for name in filter(None, listed.split("\0")):
            if not name.startswith("web/") and (ROOT / name).is_file():
                (origin / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, origin / name)
        self.env = {name: value for name, value in os.environ.items() if name in ("PATH", "HOME", "TMPDIR", "LANG")}
        gh = self.home / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text(
            '#!/bin/sh\n[ "$1 $2 $3" = "repo clone ankush-neatlogs/plotarmor" ] || exit 1\nshift 3\n'
            'folder=plotarmor\nif [ $# -gt 0 ] && [ "$1" != "--" ]; then folder=$1; shift; fi\n[ "$1" = "--" ] && shift\n'
            f'exec git clone -q "$@" file://{origin} "$folder"\n'
        )
        gh.chmod(0o755)
        self.env["PATH"] = f"{gh.parent}{os.pathsep}{self.env['PATH']}"
        who = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
        for command in (["init", "-q"], ["add", "-A"], [*who, "commit", "-q", "-m", "clean"]):
            subprocess.run(["git", *command], cwd=origin, check=True, env=self.env, capture_output=True)
        # The show uses a tag. The page works from there, on no branch, whatever its number is.
        script = (ROOT / "docs" / "demo-script.md").read_text(encoding="utf-8")
        for tag in set(re.findall(r"--branch (jury-\d+)", script)):
            subprocess.run(["git", "tag", tag], cwd=origin, check=True, env=self.env, capture_output=True)
        (origin / "after-the-tag").write_text("main has moved on\n")
        subprocess.run(["git", "add", "-A"], cwd=origin, check=True, env=self.env, capture_output=True)
        subprocess.run(["git", *who, "commit", "-q", "-m", "later"], cwd=origin, check=True, env=self.env, capture_output=True)
        self.folder = self.home / "user"
        self.folder.mkdir()

    def follow(self, page: str) -> int:
        """Do what the page says. Returns how many blocks there were."""
        text = (ROOT / page).read_text(encoding="utf-8")
        blocks = list(BLOCK.finditer(text))
        self.assertEqual(len(blocks), text.count("\n```") // 2, f"{page} has a block that this test does not see")
        output = ""
        for number, block in enumerate(blocks, 1):
            with self.subTest(page, block=number):
                kind, content = block["kind"], block["text"]
                if kind == "sh":
                    output = self.shell(content)
                elif kind == "python":
                    name = re.search(r"Save this as `([\w.]+)`", block["before"])
                    more = re.search(r"Add this at the end of `([\w.]+)`", block["before"])
                    if more:
                        with (self.folder / more[1]).open("a", encoding="utf-8") as file:
                            file.write(f"\n{content}")
                    elif name:
                        (self.folder / name[1]).write_text(content, encoding="utf-8")
                    else:
                        output = self.shell(f".venv/bin/python - <<'EOF'\n{content}EOF")
                else:
                    self.assertEqual(kind, "text")
                    self.compare(self.same_place(content), self.same_place(output))
        return len(blocks)

    def compare(self, shown: str, real: str) -> None:
        """The same text, or the parts of it that the page shows, in their order."""
        if CUT not in shown:
            self.assertEqual(shown, real)
        for part in shown.split(CUT):
            self.assertIn(part, real)
            real = real.split(part, 1)[1] if part else real

    def shell(self, commands: str) -> str:
        """Run the lines in one shell. `cd` holds for the blocks after it, as in a terminal."""
        # The page says which commands end with "no". Every other one has to work.
        lines = [
            f"if {line}; then echo it was not refused >&2; exit 99; fi" if "# refused" in line else line
            for line in commands.splitlines()
        ]
        commands = "\n".join(re.sub(r"\s+# refused[^;]*", "", line) for line in lines)
        served = [line for line in commands.splitlines() if SERVE.match(line)]
        said = ""
        for line in served:
            said += self.serve(line)
            commands = commands.replace(line, "")
        done = subprocess.run(
            ["bash", "-e", "-c", f"{commands}\npwd > {self.home}/where"],
            cwd=self.folder, env=self.env, capture_output=True, text=True, timeout=300,
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, f"{commands}\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}")
        self.folder = Path((self.home / "where").read_text(encoding="utf-8").strip())
        if ".venv/bin/python" in commands:
            self.assertEqual(done.stderr, "", "a program of the page prints a warning")
        return said + done.stdout

    def serve(self, line: str) -> str:
        """It runs until Ctrl-C. A test may only open a free port."""
        process = subprocess.Popen(
            [*shlex.split(line), "--port", "0"],
            cwd=self.folder, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )  # fmt: skip
        self.addCleanup(process.kill)
        assert process.stdout is not None
        said = ""
        for said_now in process.stdout:
            said += said_now
            if "http://127.0.0.1:" in said_now:
                break
        self.assertIn("http://127.0.0.1:", said, line)
        process.send_signal(signal.SIGINT)
        self.assertIn("Stopped", process.communicate(timeout=60)[0])
        return said

    def same_place(self, text: str) -> str:
        """A new directory and a free port each time."""
        text = re.sub(r"/\S*/plotarmor-demo-\w+", "DIR", text)
        return re.sub(r"127\.0\.0\.1:\d+", "127.0.0.1:PORT", text)

    def test_the_demo_script(self) -> None:
        self.assertGreaterEqual(self.follow("docs/demo-script.md"), 6)
        self.assertRegex(self.folder.name, r"jury-\d+")
        self.assertFalse((self.folder / "after-the-tag").exists())

    def test_the_readme(self) -> None:
        self.assertGreaterEqual(self.follow("README.md"), 4)

    def test_the_quickstart(self) -> None:
        self.assertGreaterEqual(self.follow("docs/quickstart.md"), 7)
        left = subprocess.run(
            ["git", "status", "--short"], cwd=self.folder, env=self.env, capture_output=True, text=True, check=True
        )
        self.assertNotIn(".plotarmor", left.stdout)  # what an agent sent must not be committed by accident

    def test_every_link_goes_somewhere(self) -> None:
        for page in (
            "README.md", "docs/quickstart.md", "docs/wrapping-tools.md", "docs/demo-script.md", "docs/assess.md",
            "docs/frameworks.md",
        ):  # fmt: skip
            text = (ROOT / page).read_text(encoding="utf-8")
            for target, anchor in re.findall(r"\]\((?!https?:)([^)#]*)(?:#([^)]*))?\)", text):
                file = (ROOT / page).parent / target if target else ROOT / page
                with self.subTest(page, link=target, anchor=anchor):
                    self.assertTrue(file.exists())
                    if anchor:
                        titles = re.findall(r"^#+ (.+)$", file.read_text(encoding="utf-8"), re.MULTILINE)
                        ids = [re.sub(r"[^\w -]", "", title).lower().replace(" ", "-") for title in titles]
                        self.assertIn(anchor, ids)


if __name__ == "__main__":
    unittest.main()
