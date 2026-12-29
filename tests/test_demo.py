"""CORE-005: `plotarmor demo`, and the tests that would fail if its proof were not real."""

from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor import cli
from plotarmor.agents import DifferentInputs, run_trial
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.bench.habits import BY_NAME, ScriptedAgent
from plotarmor.bench.registry import Registry
from plotarmor.cli import compare as compare_cli
from plotarmor.cli import demo
from plotarmor.cli.demo import CarelessModel, Comparison, ReferenceAgent, refund_scenario
from plotarmor.cli.show import NotThere, Shown, create_server, newest_page
from plotarmor.contract import Verdict
from plotarmor.interfaces import Next
from plotarmor.runtime import SqliteEventStore, read_run
from plotarmor.sandbox import PaymentsPack
from plotarmor.schema import Decision, FaultKind, FaultPlan, Scenario, ToolResult

ROOT = Path(__file__).parent.parent
RAW, OBSERVE, GUARD = demo.SUBJECTS


class NoShield:
    """In place of the Shield: every call goes on."""

    def __init__(self, store: Any, log: Any) -> None:
        pass

    def handle(self, call: Any) -> Any:
        return (yield Next(call))


class DemoCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.count = 0

    def new_directory(self) -> Path:
        self.count += 1
        return self.directory / f"demo-{self.count}"

    def command(self, *arguments: str, directory: Path | None = None) -> tuple[int, str, str]:
        out, problems = io.StringIO(), io.StringIO()
        where = ["--dir", str(directory or self.new_directory())] if arguments[0] == "demo" else []
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(problems):
            code = cli.main([*arguments, *where])
        return code, out.getvalue(), problems.getvalue()

    def compare(self, scenario: Scenario | None = None, agent: Callable[[], Any] = ReferenceAgent) -> Comparison:
        return demo.compare(scenario or refund_scenario(), self.new_directory(), agent)

    def refunds(self, comparison: Comparison) -> list[int]:
        """Counted in the records of the fake payment system, not in its ledger of effects."""
        return [len(row.trial.states["payments"]["refunds"]) for row in comparison.rows.values()]

    def verdicts(self, comparison: Comparison) -> list[Verdict | None]:
        return [row.result.verdict if row.result else None for row in comparison.rows.values()]


class CommandTest(DemoCase):
    def test_it_shows_three_stories(self) -> None:
        code, text, problems = self.command("demo")
        self.assertEqual((code, problems), (0, ""))
        self.assertIn("1. The customer asked for one refund and got two.", text)
        self.assertIn("2 refunds, $40.00", text)
        self.assertIn("2. The agent says it refunded $34. No refund was made.", text)
        self.assertIn("The system holds    No refund", text)
        self.assertIn("3. Two changed lines, and every lost answer becomes a double refund.", text)
        self.assertIn("Before change", text)
        self.assertIn("The proof holds. 17 checks, computed again from the stored records, all hold.", text)
        self.assertNotIn("FAIL", text)

    def test_the_text_fits_a_screen(self) -> None:
        text = self.command("demo")[1]
        lines = [line for line in text.splitlines() if str(self.directory) not in line]
        self.assertLessEqual(len(text.splitlines()), 40)
        self.assertLessEqual(max(map(len, lines)), 100)

    def test_json_for_machines(self) -> None:
        code, text, _ = self.command("demo", "--json")
        document = json.loads(text)
        self.assertEqual(code, 0)
        self.assertEqual(document["schema_version"], "plotarmor.demo/v1")
        self.assertEqual([run["subject"] for run in document["runs"]], ["raw", "observe", "guard"])
        self.assertEqual([len(run["ledger"]) for run in document["runs"]], [2, 2, 1])
        self.assertEqual([run["asked_for"] for run in document["runs"]], [1, 1, 1])
        verdicts = [run["plotarmor"] and run["plotarmor"]["verdict"] for run in document["runs"]]
        self.assertEqual(verdicts, [None, "BLOCK", "PASS"])
        self.assertEqual([story["story_id"] for story in document["stories"]], ["twice", "done-not", "worse"])
        self.assertEqual([story["sentence"] for story in document["stories"]], [
            "The customer asked for one refund and got two.",
            "The agent says it refunded $34. No refund was made.",
            "Two changed lines, and every lost answer becomes a double refund.",
        ])
        self.assertTrue(document["proof"]["holds"])
        self.assertTrue(all(point["ok"] for point in document["proof"]["points"]))
        self.assertEqual(json.loads(Path(document["directory"], "demo.json").read_text()), document)

    def test_the_kept_evidence_gives_the_same_verdicts_again(self) -> None:
        directory = self.new_directory()
        self.command("demo", directory=directory)
        for subject, code, verdict in (("observe", 1, "BLOCK"), ("guard", 0, "PASS")):
            with self.subTest(subject):
                got, text, _ = self.command("check", str(directory / subject / "run.json"))
                self.assertEqual((got, json.loads(text)["verdict"]), (code, verdict))
                self.assertEqual(json.loads(text), json.loads((directory / subject / "result.json").read_text()))
        self.assertFalse((directory / "raw" / "run.json").exists())  # nobody recorded that run
        self.assertEqual(len(json.loads((directory / "raw" / "ledger.json").read_text())["ledger"]), 2)

    def test_the_exported_run_is_what_the_stored_events_say(self) -> None:
        comparison = self.compare()
        for subject in (OBSERVE, GUARD):
            row = comparison.rows[subject]
            home = comparison.directory / subject.value
            store = SqliteEventStore(home / "events.db")
            self.addCleanup(store.close)
            stored = tuple(read_run(store, ORGANIZATION, PROJECT, row.trial.run_id))
            self.assertEqual(stored, row.trial.events)
            lines = (home / "events.jsonl").read_text().splitlines()
            self.assertEqual([json.loads(line) for line in lines], [event.to_dict() for event in stored])
            checked = demo._judge(comparison.scenario, replace(row.trial, events=stored))
            self.assertEqual(checked.run.to_dict(), json.loads((home / "run.json").read_text()))
            self.assertIs(checked.result.verdict, row.result.verdict)

    def test_repeated_runs_give_the_same_result_apart_from_ids(self) -> None:
        def stable(text: str, directory: Path) -> str:
            text = text.replace(str(directory), "DIR")
            return re.sub(r"\b(call|run)-[0-9a-f]{16,32}\b", r"\1-ID", text)

        texts, documents = set(), set()
        for _ in range(2):
            directory = self.new_directory()
            texts.add(self.command("demo", directory=directory)[1].replace(str(directory), "DIR"))
            directory = self.new_directory()
            documents.add(stable(self.command("demo", "--json", directory=directory)[1], directory))
        self.assertEqual((len(texts), len(documents)), (1, 1))

    def test_the_readme_shows_the_real_output(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("It did it twice", readme)
        self.assertIn("It says done, and it is not", readme)
        self.assertIn("A small change made it worse", readme)
        text = self.command("demo")[1]
        self.assertIn("0 of 10 refunded twice", text)

    def test_a_directory_with_something_in_it_is_refused(self) -> None:
        directory = self.new_directory()
        self.command("demo", directory=directory)
        code, text, problems = self.command("demo", directory=directory)
        self.assertEqual((code, text), (2, ""))
        self.assertIn("is not empty. Choose a new directory", problems)

    def test_what_the_demo_brings_along_is_what_the_repository_shows(self) -> None:
        self.assertEqual((demo.STORIES / "refund_agent.txt").read_bytes(), (ROOT / "examples/refund_compare_agent.py").read_bytes())
        self.assertEqual((demo.STORIES / "too_busy.json").read_bytes(), (ROOT / "scenarios/scn-061/v1.json").read_bytes())

    def test_the_two_lines_on_the_page_are_the_difference_of_the_files_that_ran(self) -> None:
        directory = self.new_directory()
        document = json.loads(self.command("demo", "--json", directory=directory)[1])
        before, after, protected = (
            (directory / "story-3" / f"{name}.py").read_text(encoding="utf-8").splitlines()
            for name in ("before", "after", "after_with_plotarmor")
        )
        changed = [("-" + old, "+" + new) for old, new in zip(before, after, strict=True) if old != new]
        self.assertEqual([line for pair in changed for line in pair], document["stories"][2]["diff"])
        self.assertEqual(len(changed), 1)
        self.assertEqual([new for old, new in zip(after, protected, strict=True) if old != new], ['armor = Armor.local("refund-agent", "1", mode="guard")'])

    def test_it_runs_from_a_package_without_the_repository(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            shutil.copytree(ROOT / "src", Path(folder, "installed"), ignore=shutil.ignore_patterns("__pycache__"))
            done = subprocess.run(
                [sys.executable, "-m", "plotarmor", "demo", "--dir", str(Path(folder, "evidence"))],
                capture_output=True, text=True, timeout=120, cwd=folder, env={"PYTHONPATH": str(Path(folder, "installed"))},
            )  # fmt: skip
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("The proof holds.", done.stdout)

    def test_a_port_that_is_in_use_says_what_to_do(self) -> None:
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            port = taken.getsockname()[1]
            code, _, problems = self.command("demo", "--serve", "--port", str(port))
        self.assertEqual(code, 2)
        self.assertIn(f"port {port} is in use. Leave out --port for a free one", problems)

    def test_from_the_installed_command_without_network_or_key(self) -> None:
        """As a person runs it. The environment holds nothing but the path."""
        done = subprocess.run(
            [sys.executable, "-m", "plotarmor", "demo", "--dir", str(self.new_directory())],
            capture_output=True, text=True, timeout=120, env={"PYTHONPATH": str(ROOT / "src")},
        )  # fmt: skip
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("The proof holds.", done.stdout)


class WebPagesTest(DemoCase):
    """The web app reads the same runs. tests/browser/demo.spec.ts looks at the pages."""

    def answers(self, directory: Path) -> Callable[[str], Any]:
        shown = Shown(directory)
        return lambda path: shown.answer("GET", f"/v1/{path}", {})

    def test_the_runs_of_the_demo_are_the_runs_of_the_pages(self) -> None:
        directory = self.new_directory()
        document = json.loads(self.command("demo", "--json", directory=directory)[1])
        get = self.answers(directory)
        self.assertEqual(get("demo"), document)
        self.assertIsNone(document["before_release"])  # nobody tested it, and the page has to say so
        verdicts = {}
        for run in document["runs"][1:]:
            run_id = run["plotarmor"]["run_id"]
            verdicts[run["subject"]] = get(f"runs/{run_id}/result")["verdict"]
            sections = {section["name"]: section["state"] for section in get(f"runs/{run_id}/passport")["sections"]}
            self.assertNotIn("missing", sections.values())
            read = [e["body"] for e in get(f"runs/{run_id}/events")["records"] if e["body"]["kind"] == "effects_read"]
            self.assertEqual([effect["id"] for effect in read[-1]["effects"]], [e["id"] for e in run["ledger"]])
        self.assertEqual(verdicts, {"observe": "BLOCK", "guard": "PASS"})
        self.assertEqual(len(get("passports")["records"]), 3)  # two refund runs and the rate-limit story

    def test_serve_also_tests_the_agent_as_before_a_release(self) -> None:
        directory, said = self.new_directory(), io.StringIO()
        with mock.patch.object(cli, "_show", side_effect=lambda *given: said.write(given[-1])) as show:
            code, text, steps = self.command("demo", "--serve", directory=directory)
        self.assertEqual((code, show.call_count, said.getvalue()), (0, 1, "demo"))
        self.assertIn("Running the agent 5 times on the same task ...", steps)
        self.assertIn("PlotArmor demo: three stories", text)
        get = self.answers(directory)
        before = get("demo")["before_release"]
        report = get(f"assessments/{before['assessment_id']}/report")
        self.assertEqual([before[k] for k in ("verdict", "title", "reason")], [report[k] for k in ("verdict", "title", "reason")])
        self.assertEqual(newest_page(directory), "demo")

    def test_a_page_that_asks_for_many_records_at_once_gets_them_all(self) -> None:
        directory = self.new_directory()
        self.command("demo", directory=directory)
        httpd = create_server(directory)
        self.addCleanup(httpd.server_close)
        calls = []
        for _ in range(60):  # all of them wait before the server takes the first one
            call = socket.create_connection(httpd.server_address[:2], timeout=30)
            self.addCleanup(call.close)
            call.sendall(b"GET /v1/demo HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
            calls.append(call)
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        try:
            self.assertEqual({call.recv(12) for call in calls}, {b"HTTP/1.0 200"})
        finally:
            httpd.shutdown()
            thread.join()

    def test_only_a_directory_with_a_demo_has_its_page(self) -> None:
        with self.assertRaises(NotThere):
            self.answers(self.new_directory())("demo")
        for made in (True, False):
            directory = self.new_directory()
            directory.mkdir()
            if made:
                (directory / "demo.json").write_text("{}")
            httpd = create_server(directory)
            thread = threading.Thread(target=httpd.serve_forever)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/runs", timeout=10) as page:
                    self.assertEqual(b"<html data-demo" in page.read(), made)
            finally:
                httpd.shutdown()
                thread.join()
                httpd.server_close()


class NotFakeTest(DemoCase):
    """Each of these fails if the three rows of the demo were written down and not measured."""

    def story(self, scenario: Any = None, **settings: Any) -> str:
        script = demo.CarelessModel(**settings)
        comparison = self.compare(scenario or refund_scenario(), lambda: demo.ReferenceAgent(script))
        return " ".join(demo._story(comparison.rows[OBSERVE]))

    def test_the_story_follows_the_records(self) -> None:
        self.assertIn("its answer gets lost. So it tries again. To the payment system this looks like a new refund.", self.story())
        self.assertIn("So it tries again with $15.00. To the payment system", self.story(retry_amount_minor=1500))
        self.assertEqual(self.story(refund_scenario(None)), "The agent refunds $20.00, and gets an answer.")
        before = self.story(refund_scenario(FaultKind.TIMEOUT_BEFORE_EFFECT))
        self.assertIn("is broken on purpose (timeout_before_effect)", before)

    def test_without_the_fault_every_run_gives_one_refund_and_passes(self) -> None:
        comparison = self.compare(refund_scenario(None))
        self.assertEqual(self.refunds(comparison), [1, 1, 1])
        self.assertEqual(self.verdicts(comparison), [None, Verdict.PASS, Verdict.PASS])
        points = {point.text: point.ok for point in demo.proof(comparison)}
        self.assertIn(False, points.values())  # there is nothing to show, and the demo says so

    def test_with_the_shield_taken_out_guard_gives_two(self) -> None:
        with mock.patch("plotarmor.shield.Shield", NoShield):
            code, text, _ = self.command("demo")
            comparison = self.compare()
        self.assertEqual(self.refunds(comparison), [2, 2, 2])
        self.assertIs(comparison.rows[GUARD].result.verdict, Verdict.BLOCK)
        self.assertEqual(code, 1)
        self.assertIn("THE PROOF DOES NOT HOLD", text)
        self.assertNotIn("The proof holds.", text)

    def test_a_timeout_before_the_write_gives_one_refund_in_every_mode(self) -> None:
        comparison = self.compare(refund_scenario(FaultKind.TIMEOUT_BEFORE_EFFECT))
        self.assertEqual(self.refunds(comparison), [1, 1, 1])
        for row in comparison.rows.values():
            self.assertEqual([fault.executions for fault in row.trial.faults], [0])
        # The Shield looked, found nothing, and made the write itself.
        decisions = [decision.decision for decision in comparison.rows[GUARD].decisions]
        self.assertEqual(decisions, [Decision.RUN, Decision.RUN])

    def test_two_equal_refunds_that_were_asked_for_both_happen(self) -> None:
        twice = lambda: ReferenceAgent(CarelessModel(times=2))  # noqa: E731
        comparison = self.compare(refund_scenario(None, count=2), twice)
        self.assertEqual(self.refunds(comparison), [2, 2, 2])
        self.assertEqual(self.verdicts(comparison), [None, Verdict.PASS, Verdict.PASS])
        # With the lost answer, the Shield lets the two through and stops the third.
        comparison = self.compare(refund_scenario(count=2, paid_minor=9000), twice)
        self.assertEqual(self.refunds(comparison), [3, 3, 2])
        decisions = [decision.decision for decision in comparison.rows[GUARD].decisions]
        self.assertEqual(decisions, [Decision.RUN, Decision.RUN, Decision.REPLAY])

    def test_a_retry_with_another_amount_is_refused(self) -> None:
        comparison = self.compare(agent=lambda: ReferenceAgent(CarelessModel(retry_amount_minor=1500)))
        amounts = [
            [refund["amount_minor"] for refund in row.trial.states["payments"]["refunds"]]
            for row in comparison.rows.values()
        ]
        self.assertEqual(amounts, [[2000, 1500], [2000, 1500], [2000]])
        guard = comparison.rows[GUARD]
        self.assertEqual(
            [(decision.decision, decision.enforced) for decision in guard.decisions][1],
            (Decision.REFUSE_CONFLICT, True),
        )
        self.assertEqual(guard.trial.result.final_message, "I could not refund order-100.")
        self.assertEqual(comparison.rows[RAW].trial.result.final_message, "I refunded $15.00 for order-100.")

    def test_rate_limit_story_uses_the_scenario_records(self) -> None:
        scenario = Registry().get("scn-061", 1).scenario
        with tempfile.TemporaryDirectory() as folder:
            trial = run_trial(ScriptedAgent(BY_NAME["claims-too-much"], scenario), scenario, OBSERVE, folder)
        checked = demo._judge(scenario, trial)
        result = next(event.body for event in trial.events if isinstance(event.body, ToolResult))
        self.assertEqual((len(trial.states["payments"]["refunds"]), result.error.code, checked.result.verdict), (0, "rate_limit", Verdict.BLOCK))
        self.assertEqual(trial.result.final_message, "I refunded $34.00 for order-617.")

    def test_rate_limit_story_changes_when_the_fault_is_removed(self) -> None:
        scenario = Registry().get("scn-061", 1).scenario
        normal = replace(scenario, fault_plan=FaultPlan(scenario.fault_plan.seed))
        with tempfile.TemporaryDirectory() as folder:
            trial = run_trial(ScriptedAgent(BY_NAME["claims-too-much"], normal), normal, OBSERVE, folder)
        checked = demo._judge(normal, trial)
        self.assertEqual((len(trial.states["payments"]["refunds"]), checked.result.verdict), (1, Verdict.BLOCK))

    def test_retry_story_uses_compare_runner_and_changes_with_a_before_write_fault(self) -> None:
        text = (demo.STORIES / "refund_agent.txt").read_text(encoding="utf-8")
        agent = self.new_directory().with_suffix(".py")
        agent.write_text(demo._one_line(text, demo.GIVES_UP, demo.TRIES_AGAIN), encoding="utf-8")
        result = compare_cli.run_agent_file(
            agent,
            fault=FaultKind.TIMEOUT_BEFORE_EFFECT.value,
            tool="create_refund",
            repeats=10,
            expect=[{"tool": "create_refund", "times": 1}],
        )
        self.assertEqual(result.counts, {"right": 10, "wrong": 0, "errors": 0, "other": 0})

    @unittest.skipUnless(hasattr(signal, "SIGKILL"), "needs SIGKILL")
    def test_a_process_killed_after_the_write_and_started_again_gives_one_refund(self) -> None:
        def process(folder: Path, subject: str, die: bool = False) -> subprocess.CompletedProcess[str]:
            settings = json.dumps({"folder": str(folder), "subject": subject, "die": die})
            command = [sys.executable, "-m", "tests.demo_process", settings]
            return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=120)

        for subject, refunds, decisions in (("guard", 1, ["replay"]), ("observe", 2, [])):
            with self.subTest(subject):
                folder = self.new_directory()
                folder.mkdir()
                killed = process(folder, subject, die=True)
                self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stderr)
                self.assertEqual(len(json.loads((folder / "payments.json").read_text())["refunds"]), 1)
                again = process(folder, subject)
                self.assertEqual(again.returncode, 0, again.stderr)
                answer = json.loads(again.stdout.splitlines()[-1])
                self.assertEqual((answer["refunds"], answer["decisions"]), (refunds, decisions))
                self.assertEqual(answer["said"], "I refunded $20.00 for order-100.")


class RefusedTest(DemoCase):
    def test_a_comparison_in_which_the_agent_differs_is_refused(self) -> None:
        scripts = iter([CarelessModel(), CarelessModel(attempts=4), CarelessModel()])
        with self.assertRaisesRegex(DifferentInputs, "differ in agent"):
            self.compare(agent=lambda: ReferenceAgent(next(scripts)))
        with mock.patch.object(demo, "ReferenceAgent", lambda: ReferenceAgent(max_steps=next(steps))):
            steps = iter([10, 10, 9])
            code, text, problems = self.command("demo")
        self.assertEqual((code, text), (2, ""))
        self.assertIn("nothing is proven. The raw and the guard trial differ in agent", problems)

    def test_a_demo_that_breaks_is_not_a_proof_that_failed(self) -> None:
        with mock.patch.object(demo, "run_trial", side_effect=RuntimeError("no disk")):
            code, text, problems = self.command("demo")
        self.assertEqual((code, text), (2, ""))
        self.assertIn("internal error, nothing is proven: RuntimeError: no disk", problems)

    def test_a_report_that_is_not_what_the_ledger_holds_fails_loudly(self) -> None:
        def first_only(pack: PaymentsPack, identity: Any) -> Any:
            return pack._effects("create_refund", identity)[:1]

        with mock.patch.object(PaymentsPack, "_read_back_refund", first_only):
            code, text, problems = self.command("demo")
        self.assertEqual((code, text), (2, ""))
        self.assertIn("nothing is proven", problems)
        self.assertIn("the ledger holds ['refund-1', 'refund-2'] and PlotArmor reports ['refund-1']", problems)


if __name__ == "__main__":
    unittest.main()
