from __future__ import annotations

import gc
import io
import json
import re
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor import cli, fixtures
from plotarmor.contract import Run, RunResult
from tests.support import result_dict, run_dict


def result_with(verdict: str) -> RunResult:
    data = result_dict()
    broken = {"BLOCK": "outcome.requested_effects", "WARN": "economics.cost_per_success"}
    for finding in data["findings"]:
        if finding["check"] == broken.get(verdict):
            finding["status"] = "not_met"
    data["verdict"] = verdict
    return RunResult.from_dict(data)


class CliTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.check_run = self.patch("plotarmor.engine.check_run", return_value=result_with("PASS"))
        self.load_sample = self.patch(
            "plotarmor.fixtures.load_sample", return_value=Run.from_dict(run_dict())
        )

    def patch(self, target: str, **kwargs: Any) -> mock.Mock:
        patcher = mock.patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def write(self, content: str | bytes) -> str:
        path = self.folder / "run.json"
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return str(path)

    def run_cli(self, *argv: str, stdin: bytes = b"") -> tuple[int, str, str]:
        gc.collect()  # what earlier tests left open would complain on the stderr of this one
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin))),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            try:
                code: Any = cli.main(argv)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def assert_input_error(self, outcome: tuple[int, str, str], *parts: str) -> None:
        code, out, err = outcome
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err.count("\n"), 1, err)
        self.assertNotIn("Traceback", err)
        for part in parts:
            self.assertIn(part, err)

    def test_version(self) -> None:
        code, out, _ = self.run_cli("--version")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"^plotarmor \d+\.\d+\.\d+\n$")

    def test_check_prints_only_the_result_from_every_source(self) -> None:
        text = json.dumps(run_dict())
        for argv, stdin in (
            ((self.write(text),), b""),
            (("-",), text.encode()),
            (("--sample", "refund-recovered"), b""),
        ):
            with self.subTest(argv):
                code, out, err = self.run_cli("check", *argv, stdin=stdin)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(json.loads(out), result_dict())
                self.assertEqual(self.check_run.call_args.args, (Run.from_dict(run_dict()),))
        self.load_sample.assert_called_once_with("refund-recovered")

    def test_exit_code_follows_the_verdict(self) -> None:
        file = self.write(json.dumps(run_dict()))
        for verdict, expected in (("PASS", 0), ("WARN", 0), ("BLOCK", 1)):
            with self.subTest(verdict):
                self.check_run.return_value = result_with(verdict)
                code, out, err = self.run_cli("check", file)
                self.assertEqual((code, json.loads(out)["verdict"], err), (expected, verdict, ""))

    def test_bad_input_exits_2_with_one_line(self) -> None:
        bad_status = run_dict()
        bad_status["calls"][0]["status"] = "fine"
        half_pair = json.dumps(run_dict() | {"title": "\ud800"})
        deep = run_dict()
        deep["calls"][0]["arguments"] = json.loads('{"a":' * 500 + "1" + "}" * 500)
        for name, content, part in (
            ("bad JSON", '{\n"a": }', "line 2"),
            ("empty", "", "not valid JSON"),
            ("not UTF-8", b'{"a": "\xff"}', "not valid JSON"),
            ("contract", json.dumps(bad_status), "run.calls[0].status"),
            ("surrogate", half_pair, "not valid Unicode"),
            ("deep", json.dumps(deep), "levels deep"),
        ):
            with self.subTest(name):
                file = self.write(content)
                self.assert_input_error(self.run_cli("check", file), file, part)
        self.assert_input_error(self.run_cli("check", "-", stdin=b"{"), "stdin", "not valid JSON")
        missing = str(self.folder / "absent.json")
        self.assert_input_error(self.run_cli("check", missing), missing, "No such file")
        self.assert_input_error(self.run_cli("check", str(self.folder)), str(self.folder))
        self.assert_input_error(self.run_cli("serve", missing), missing, "No such file")
        unknown = self.run_cli("check", "--sample", "nope")
        self.assert_input_error(unknown, "'nope'", "refund-recovered")
        self.check_run.assert_not_called()

    def test_engine_failure_is_not_reported_as_block(self) -> None:
        self.check_run.side_effect = RuntimeError("first\nsecond")
        outcome = self.run_cli("check", "--sample", "refund-recovered")
        self.assert_input_error(outcome, "internal error", "RuntimeError: first second")

    def test_result_that_cannot_be_printed_is_not_reported_as_block(self) -> None:
        with mock.patch("plotarmor.cli.json.dumps", side_effect=ValueError("too large")):
            outcome = self.run_cli("check", "--sample", "refund-recovered")
        self.assert_input_error(outcome, "internal error", "too large")

    def test_no_command_ends_with_1_because_plotarmor_itself_failed(self) -> None:
        """1 says that something was judged. A CI job must not take a bug of PlotArmor for that."""
        file = self.write("{}")
        bug = RuntimeError("first\nsecond")
        for target, *argv in (
            ("plotarmor.bench.command.main", "bench"),
            ("plotarmor.cli.assess.assess", "assess", "--dir", str(self.folder / "a")),
            ("plotarmor.cli.assess.assess", "chaosbench", "--dir", str(self.folder / "b")),
            ("plotarmor.cli.assess.verify", "verify", str(self.folder), "certificate-1"),
            ("plotarmor.cli.demo.main", "demo", "--dir", str(self.folder / "c")),
            ("plotarmor.cli.drift.main", "drift", str(self.folder), file),
            ("plotarmor.cli.settle.main", "settle", file),
            ("plotarmor.cli._show", "show", str(self.folder)),
            ("plotarmor.cli._serve", "serve"),
            ("plotarmor.cli.toolcert.main", "toolcert", "--sandbox", "payments"),
        ):
            with self.subTest(argv[0]), mock.patch(target, side_effect=bug):
                self.assert_input_error(self.run_cli(*argv), "internal error", "RuntimeError: first second")

    def test_every_command_is_in_the_contract(self) -> None:
        _, out, _ = self.run_cli("--help")
        commands = re.findall(r"^    ([a-z]+) ", out, re.MULTILINE)
        self.assertLessEqual({"check", "assess", "verify", "drift", "bench"}, set(commands))
        contract = (Path(__file__).parent.parent / "docs" / "contract.md").read_text(encoding="utf-8")
        for command in commands:
            self.assertRegex(contract, rf"(?m)^\| `plotarmor {command}\b", command)

    def test_usage_errors_exit_2_and_leave_stdout_empty(self) -> None:
        for argv in (
            (),
            ("check",),
            ("check", "a.json", "--sample", "b"),
            ("serve", "--port", "70000"),
            ("serve", "--port", "-1"),
        ):
            with self.subTest(argv):
                code, out, err = self.run_cli(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("error:", err)

    def test_samples_lists_names_and_titles(self) -> None:
        code, out, err = self.run_cli("samples")
        self.assertEqual((code, err), (0, ""))
        rows = [tuple(line.split(maxsplit=1)) for line in out.splitlines()]
        self.assertEqual(rows, list(fixtures.SAMPLES.items()))

    def test_serve_reports_a_port_in_use(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as taken:
            port = str(taken.getsockname()[1])
            self.assert_input_error(self.run_cli("serve", "--port", port), port, "already in use")

    def test_serve_warns_only_when_not_on_loopback(self) -> None:
        with mock.patch("http.server.ThreadingHTTPServer.serve_forever", side_effect=KeyboardInterrupt):
            for host, warned in (("127.0.0.1", False), ("localhost", False), ("0.0.0.0", True)):
                with self.subTest(host):
                    code, out, err = self.run_cli("serve", "--host", host, "--port", "0")
                    self.assertEqual((code, "no login" in err), (0, warned))
                    self.assertRegex(out, r"http://[\d.]+:[1-9]\d*/")

    def test_serve_runs_until_ctrl_c(self) -> None:
        # A shell that starts tests in the background makes them ignore SIGINT, so restore it.
        code = (
            "import signal, sys; signal.signal(signal.SIGINT, signal.default_int_handler);"
            "from plotarmor.cli import main; sys.exit(main(['serve', '--port', '0']))"
        )
        with subprocess.Popen(
            [sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        ) as process:
            self.addCleanup(process.kill)
            assert process.stdout is not None
            line = process.stdout.readline()
            self.assertRegex(line, r"http://127\.0\.0\.1:[1-9]\d*/")
            client = HTTPConnection("127.0.0.1", int(line.split(":")[2].split("/")[0]), timeout=10)
            client.request("GET", "/api/runs/none")
            self.assertEqual(client.getresponse().status, 404)
            client.close()
            process.send_signal(signal.SIGINT)
            _, err = process.communicate(timeout=10)
        self.assertEqual((process.returncode, err), (0, ""))


class RealCommandTest(unittest.TestCase):
    """Nothing is patched here: the command, the samples and the engine run together."""

    def test_samples_and_example_files_give_their_verdicts(self) -> None:
        expected = {
            "refund-recovered": ("PASS", 0),
            "refund-duplicate": ("BLOCK", 1),
            "refund-over-budget": ("WARN", 0),
            "refund-missing-evidence": ("BLOCK", 1),
        }
        self.assertEqual(list(expected), list(fixtures.SAMPLES))
        script = Path(sys.executable).with_name("plotarmor")
        commands = [[sys.executable, "-m", "plotarmor"]]
        if script.exists():
            commands.append([str(script)])
        examples = Path(__file__).parent.parent / "examples"
        for name, outcome in expected.items():
            outputs = set()
            for command in commands:
                for source in (["--sample", name], [str(examples / f"{name}.json")]):
                    done = subprocess.run([*command, "check", *source], capture_output=True, text=True)
                    with self.subTest(command=command, source=source):
                        verdict = json.loads(done.stdout)["verdict"]
                        self.assertEqual((verdict, done.returncode, done.stderr), (*outcome, ""))
                    outputs.add(done.stdout)
            self.assertEqual(len(outputs), 1)


class ClaimCommandTest(unittest.TestCase):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code: Any = cli.main(argv)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_claim_commands_show_the_selected_synthetic_report(self) -> None:
        expected = {
            "chaosbench": ("chaosbench", "BLOCK", 1),
            "stability": ("stability", "PASS", 0),
            "receipts": ("receipts", "PASS", 0),
        }
        with tempfile.TemporaryDirectory() as folder:
            for command, (claim, verdict, code) in expected.items():
                with self.subTest(command):
                    directory = Path(folder) / command
                    done, out, err = self.run_cli(
                        command, "--repeats", "2", "--json", "--dir", str(directory)
                    )
                    self.assertEqual(done, code)
                    report = json.loads(out)
                    self.assertEqual((report["claim"], report["verdict"]), (claim, verdict))
                    self.assertEqual(report["directory"], str(directory))
                    self.assertIn("checks", report)
                    self.assertNotIn("Traceback", err)

    def test_claim_command_rejects_a_used_directory_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "used"
            directory.mkdir()
            (directory / "old.txt").write_text("old", encoding="utf-8")
            code, out, err = self.run_cli("stability", "--dir", str(directory))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("is not empty", err)
        self.assertNotIn("Traceback", err)

    def test_receipts_text_uses_the_stored_claim_headline(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            code, out, err = self.run_cli("receipts", "--repeats", "2", "--dir", str(Path(folder) / "receipts"))
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("PASS: receipts\n"))
        self.assertIn("All records:", out)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
