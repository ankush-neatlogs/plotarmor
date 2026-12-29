"""`plotarmor toolcert`, and what it says about every tool of the fake systems."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from plotarmor.bench.sandbox_tools import BROKEN, sandbox_tests
from plotarmor.cli import main
from plotarmor.sandbox import PACKS
from plotarmor.toolcert import ToolCertResult, certify
from tests.toolcert_support import open_checks

MODULE = '''
from plotarmor.runtime import Armor
from plotarmor.sandbox import PaymentsPack
from plotarmor.toolcert import Policy, ToolTest

armor = Armor("agent", "1", events=":memory:")
pack = PaymentsPack({"orders": {"order-1": {"order_id": "order-1", "paid_minor": 500, "currency": "USD"}}})


@armor.tool(side_effect="read", timeout_ms=500)
def ping(name: str) -> dict:
    return {"name": name}


def plain(name: str) -> dict:
    return {"name": name}


lookup = ToolTest(
    tool=pack.tools()["get_order"], environment="sandbox", examples=[{"order_id": "order-1"}],
    failures={"order_not_found": {"order_id": "order-2"}}, state=pack.state,
    policy=Policy(("read",), ("payments:read",)),
)


def tests() -> list[ToolTest]:
    return [lookup]
'''


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(["toolcert", *argv])
    return code, out.getvalue(), err.getvalue()


class PacksTest(unittest.TestCase):
    def test_every_tool_of_every_pack_gets_the_right_result(self) -> None:
        # Its definition says "unknown" on purpose, so that the Shield answers a repeat.
        known_open = {"insert_row": {"idempotency": "not_assessed"}}
        for name in PACKS:
            for test in sandbox_tests(name):
                tool = test.tool.definition.name
                with self.subTest(pack=name, tool=tool):
                    result = certify(test)
                    result.verify()
                    self.assertEqual(open_checks(result), known_open.get(tool, {}), result.text())

    def test_the_broken_refund_tool(self) -> None:
        self.assertEqual(open_checks(certify(sandbox_tests(BROKEN)[0])), {"idempotency": "not_met"})


class CommandTest(unittest.TestCase):
    def test_a_good_and_a_broken_refund_tool(self) -> None:
        code, out, _ = run("--sandbox", "payments", "--tool", "create_refund")
        self.assertEqual(code, 0)
        self.assertLess(out.index("4 effects will stay there"), out.index("create_refund, version 1: CERTIFIED"))
        code, out, _ = run("--sandbox", BROKEN)
        self.assertEqual(code, 1)
        self.assertIn("NOT CERTIFIED", out)
        self.assertIn("The same call with the same key had a second effect", out)

    def test_many_tools_are_shown_in_short(self) -> None:
        code, out, _ = run("--sandbox", "payments")
        self.assertEqual(code, 0)
        self.assertIn("4 of 4 tools are certified", out)

    def test_the_json_holds_the_result_and_can_be_checked_again(self) -> None:
        code, out, _ = run("--sandbox", BROKEN, "--json")
        report = json.loads(out)
        self.assertEqual((code, report["status"]), (1, "not_met"))
        ToolCertResult.from_dict(report["results"][0]).verify()

    def test_wrong_input_exits_with_2(self) -> None:
        cases = [
            ((), "name your tools"),
            (("--sandbox", "nothing"), "there is no sandbox 'nothing'; choose from payments"),
            (("--sandbox", "payments", "--tool", "nothing"), "there is no tool 'nothing'"),
            (("no_such_module_here:x",), "cannot import no_such_module_here"),
        ]
        for argv, text in cases:
            with self.subTest(argv):
                code, out, err = run(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(text, err)

    def test_the_tools_of_a_module(self) -> None:
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        self.addCleanup(sys.path.__setitem__, slice(None), sys.path[:])
        self.addCleanup(sys.modules.pop, "my_toolcert_tools", None)
        with tempfile.TemporaryDirectory() as folder:
            self.addCleanup(os.chdir, here)
            Path(folder, "my_toolcert_tools.py").write_text(MODULE)
            os.chdir(folder)
            code, out, err = run("my_toolcert_tools")
            self.assertEqual(code, 0, err)
            self.assertIn("my_toolcert_tools:ping  a tool that does not declare output_schema", out)
            self.assertNotIn("plain", out, "a plain function next to tools is a helper")
            self.assertIn("my_toolcert_tools:lookup  a test of get_order", out)
            for name in ("lookup", "tests"):
                code, out, err = run(f"my_toolcert_tools:{name}")
                self.assertEqual(code, 0, out + err)
            code, _, err = run("my_toolcert_tools:ping")
            self.assertEqual(code, 2)
            self.assertIn("--environment sandbox", err)
            code, out, _ = run("my_toolcert_tools:ping", "--environment", "test", "--plan")
            self.assertEqual((code, "CERTIFIED" in out), (0, False))
            code, out, _ = run("my_toolcert_tools:ping", "--environment", "test")
            self.assertEqual(code, 1)
            self.assertIn("ping accepted a call with name as a number", out)
            code, _, err = run("my_toolcert_tools:nothing")
            self.assertEqual(code, 2)
            Path(folder, "my_plain_tools.py").write_text("def plain(name: str) -> dict: ...")
            self.addCleanup(sys.modules.pop, "my_plain_tools", None)
            self.assertIn("plain  a function that does not declare side_effect", run("my_plain_tools")[1])
            os.chdir(here)


class DocsTest(unittest.TestCase):
    def test_the_example_of_the_page_does_what_the_page_says(self) -> None:
        page = (Path(__file__).parent.parent / "docs" / "toolcert.md").read_text(encoding="utf-8")
        (code,) = re.findall(r"```python\n(.*?)```", page, re.DOTALL)
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "my_tools.py").write_text(code)
            cases = [
                (["my_tools"], 0, "my_tools:refund_test  a test of create_refund"),
                (["my_tools:refund_test", "--plan"], 0, "will stay there"),
                (["my_tools:refund_test"], 0, "create_refund, version 1: CERTIFIED"),
            ]
            for argv, exit_code, text in cases:
                with self.subTest(argv):
                    command = [sys.executable, "-m", "plotarmor", "toolcert", *argv]
                    done = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=60)
                    self.assertEqual(done.returncode, exit_code, done.stdout + done.stderr)
                    self.assertIn(text, done.stdout)


if __name__ == "__main__":
    unittest.main()
