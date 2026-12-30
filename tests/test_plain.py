"""The short report of `plotarmor assess`: who gets it, and that it calls nothing right that is not proven."""

from __future__ import annotations

import contextlib
import fcntl
import io
import os
import pty
import re
import struct
import subprocess
import sys
import tempfile
import termios
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from plotarmor import cli
from plotarmor.cli import assess, banner, plain
from plotarmor.cli.tasks import TASKS
from plotarmor.contract import Status
from plotarmor.schema import FaultKind, FaultPlan, FaultSpec

ROOT = Path(__file__).parent.parent


def at_a_terminal(*args: str, columns: int = 100, **env: str) -> str:
    """What a person sees who runs the command in a window of that width."""
    leader, follower = pty.openpty()
    fcntl.ioctl(follower, termios.TIOCSWINSZ, struct.pack("HHHH", 50, columns, 0, 0))
    known = {name: value for name, value in os.environ.items() if name not in ("CI", "NO_COLOR", "TERM")}
    process = subprocess.Popen(
        [sys.executable, "-m", "plotarmor", *args], cwd=ROOT, stdin=follower, stdout=follower, stderr=follower,
        env={**known, "PYTHONPATH": str(ROOT / "src"), "TERM": "xterm-256color", **env},
    )  # fmt: skip
    os.close(follower)
    said = b""
    with contextlib.suppress(OSError):  # Linux ends a terminal that nobody uses with an error
        while piece := os.read(leader, 65536):
            said += piece
    os.close(leader)
    process.wait(timeout=60)
    return said.decode()


def bare(text: str) -> str:
    """Without colors, and without the lines that were taken away again."""
    return re.sub(r"\033\[[0-9;]*m", "", re.sub(r"[^\n]*\r\033\[K", "", text.replace("\r\n", "\n")))


class WhoGetsItTest(unittest.TestCase):
    def test_a_person_at_a_terminal_gets_the_short_one_and_can_ask_for_the_long_one(self) -> None:
        shown = at_a_terminal("assess", "--repeats", "2")
        self.assertIn("⣿", shown)
        short = bare(shown)
        self.assertRegex(short, r"✓  Nothing broken +2 of 2 right\n")
        self.assertIn("Now it breaks “get order”, one way at a time:\n\n  ✓  The call times out ", short)
        self.assertRegex(
            short,
            r"✗  It works, but the answer is lost\n     Agent says: +“I refunded \$20.00 for order-100”\n"
            r"     Really: +It was done twice, and it was asked for once.\n",
        )
        self.assertIn(" BLOCK   Do not ship this version.\n\n    13 / 17   right\n     4        done twice, and asked for once\n", short)
        self.assertNotIn("Running the agent", short)
        self.assertLessEqual(max(map(len, short.splitlines()[: short[: short.index("Details:")].count("\n")])), 100)

        long = at_a_terminal("assess", "--repeats", "2", "--details")
        self.assertIn("What failed", long)
        self.assertNotIn("⣿", long)

    def test_nothing_changes_in_a_pipe_and_in_ci(self) -> None:
        self.assertIn("What failed", at_a_terminal("assess", "--repeats", "2", CI="true"))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["assess", "--repeats", "2"])
        self.assertEqual(code, 1)
        self.assertTrue(out.getvalue().startswith("BLOCK: support-agent, version 1, should not be released.\n"))
        self.assertTrue(err.getvalue().startswith("Running the agent 2 times"))

    def test_only_one_form_at_a_time(self) -> None:
        for one, other in (("--plain", "--json"), ("--plain", "--details"), ("--json", "--details")):
            with self.subTest(one=one, other=other), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as stopped:
                    cli.main(["assess", one, other])
                self.assertEqual(stopped.exception.code, 2)

    def test_an_error_takes_the_waiting_line_away(self) -> None:
        shown = at_a_terminal("assess", "no-such-file.py")
        self.assertTrue(shown.rstrip().endswith("plotarmor: assess: no-such-file.py: No such file or directory"), shown[-300:])


class ShortReportTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "run"

    def report(self, task: str, guard: bool) -> str:
        out = io.StringIO()
        story = plain.Plain(out)
        story.opens()
        done = assess.assess(
            self.folder, agent=TASKS[task].agent, scenario=TASKS[task].scenario(), guard=guard, repeats=2,
            tell=story.tells, watch=story,
        )  # fmt: skip
        out.write(story.closing(done))
        return out.getvalue()

    def test_what_only_the_other_end_can_stop_is_said_and_stays_a_block(self) -> None:
        said = self.report("email", guard=True)
        self.assertIn(" BLOCK   Do not ship this version.   with the guard\n\n    10 / 11   right\n     1        done twice\n", said)
        self.assertIn("Only the system at the other end can stop a call that the network sends twice.", said)
        self.assertNotIn("run it again with --guard", said)
        self.assertNotIn("\033", said)

    def test_a_pass_and_the_stored_run_that_says_it_is_not_live(self) -> None:
        said = self.report("refund", guard=True)
        self.assertIn(" PASS   This version can ship.   with the guard\n\n    17 / 17   right\n", said)
        stored = (self.folder / plain.FILE).read_text(encoding="utf-8")
        self.assertRegex(stored, r"\AA stored run from \d+ \w+ \d{4}, \d\d:\d\d .+\. It is not live\.\n")
        self.assertEqual(stored.split("\n", 1)[1].strip(), said.strip())


class NothingUnprovenIsRightTest(unittest.TestCase):
    def row(self, effects: int | None, asked: int | None, status: Status = Status.MET) -> plain.Row:
        run = SimpleNamespace(
            effects=None if effects is None else (None,) * effects,
            requests=None if asked is None else (SimpleNamespace(count=asked),),
        )
        result = SimpleNamespace(findings=(SimpleNamespace(check=plain.OUTCOME, status=status),))
        plan = FaultPlan(1, (FaultSpec("fault-1", FaultKind.RATE_LIMIT, "send"),))
        one: Any = SimpleNamespace(run=run, result=result)
        return plain._row(plan, one, "**Done:** see [it](http://x). More.")

    def test_each_case(self) -> None:
        for effects, asked, status, right, what in (
            (1, 1, Status.MET, True, "done once"),
            (0, 1, Status.NOT_MET, False, "nothing done"),
            (3, 1, Status.NOT_MET, False, "done 3 times"),
            (1, 2, Status.NOT_MET, False, "1 of 2 done"),
            (1, 1, Status.NOT_MET, False, "done wrong"),  # as often as asked, but for somebody else
            (None, 1, Status.NOT_ASSESSED, None, "not known"),  # nobody looked into the target system
            (1, None, Status.NOT_ASSESSED, None, "done once"),  # nobody said what was asked for
        ):
            with self.subTest(effects=effects, asked=asked, status=status):
                row = self.row(effects, asked, status)
                self.assertEqual((row.right, row.what), (right, what))

    def test_really_says_how_often_it_was_asked_for_and_never_guesses_it(self) -> None:
        for effects, asked, status, said in (
            (0, 1, Status.NOT_MET, "Nothing was done."),
            (2, 1, Status.NOT_MET, "It was done twice, and it was asked for once."),
            (1, 0, Status.NOT_MET, "It was done once, and nobody asked for it."),
            (2, 0, Status.NOT_MET, "It was done twice, and nobody asked for it."),
            (1, 2, Status.NOT_MET, "It was done once, and it was asked for twice."),
            (1, 1, Status.NOT_MET, "It was done once, but not what was asked for."),
            (None, 1, Status.NOT_ASSESSED, "Nobody looked into the target system."),
            (1, None, Status.NOT_ASSESSED, "It was done once, and nobody said what was asked for."),
        ):
            with self.subTest(effects=effects, asked=asked):
                self.assertEqual(plain._really(self.row(effects, asked, status)), said)

    def test_the_words_of_the_agent_are_cut_at_a_word(self) -> None:
        self.assertEqual(self.row(1, 1).said, "Done")
        self.assertEqual(plain._cut("“I have filed the issue for you”", 40), "“I have filed the issue for you”")
        self.assertEqual(plain._cut("“I have filed the issue for you”", 22), "“I have filed the…”")
        for room in range(8, 40):
            self.assertLessEqual(len(plain._cut("“I have filed the issue for you, and more”", room)), room)


class BannerTest(unittest.TestCase):
    def test_it_fits_and_a_narrow_window_gets_less(self) -> None:
        for room, rows, widest in ((92, 14, 92), (91, 6, 61), (63, 6, 61), (62, 1, 9), (0, 0, 0)):
            with self.subTest(room=room):
                drawn = [bare(line) for line in banner.lines(room)]
                self.assertEqual(len(drawn), rows)
                self.assertLessEqual(max(map(len, drawn), default=0), widest)

    def test_nobody_gets_it_who_did_not_look(self) -> None:
        class Screen(io.StringIO):
            encoding = "utf-8"

            def isatty(self) -> bool:
                return True

        def columns(encoding: str = "utf-8", **env: str) -> int:
            screen = Screen()
            screen.encoding = encoding  # type: ignore[misc]
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(banner, "columns", return_value=100):
                return banner.fits(screen)

        self.assertEqual(columns(), 100)
        self.assertEqual([columns(NO_COLOR="1"), columns(CI="1"), columns(TERM="dumb"), columns("ascii")], [0, 0, 0, 0])
        self.assertEqual(banner.fits(io.StringIO()), 0)


if __name__ == "__main__":
    unittest.main()
