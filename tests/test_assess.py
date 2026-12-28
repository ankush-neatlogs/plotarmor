"""CLI-010: `plotarmor assess` and `plotarmor show`, from the agent to the page."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor import certificate, cli
from plotarmor.agents import Answer, InProcessAgent, Trial, run_trial
from plotarmor.cli import assess, show
from plotarmor.cli.demo import CarelessModel, ReferenceAgent, refund_scenario
from plotarmor.contract import Status, Verdict
from plotarmor.interfaces import AgentTool
from plotarmor.models import ModelResponse
from plotarmor.schema import AgentVersion, Assessment, ClaimName, UnverifiedCertificate

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "web" / "tests" / "unit" / "assess-report.json"


class AssessCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.trials: list[Trial] = []

    def assess(self, name: str = "a", **given: Any) -> assess.Done:
        """The real thing. The trials are also kept as they were, to count in the fake systems themselves."""

        def watched(*args: Any, **more: Any) -> Trial:
            self.trials.append(run_trial(*args, **more))
            return self.trials[-1]

        with mock.patch.object(assess, "run_trial", watched):
            return assess.assess(self.folder / name, **{"repeats": 2, **given})

    def area(self, done: assess.Done, name: str) -> assess.Area:
        return next(area for area in assess.areas(done.assessment) if area.name == name)

    def refunds(self) -> int:
        return sum(len(trial.states["payments"]["refunds"]) for trial in self.trials)


class ReportTest(AssessCase):
    def test_the_careless_agent_is_blocked_and_the_count_is_that_of_the_payment_system(self) -> None:
        done = self.assess()
        self.assertIs(done.assessment.verdict, Verdict.BLOCK)
        self.assertIsNone(done.certificate)
        runs, happened = len(self.trials), self.refunds()
        self.assertGreater(happened, runs)
        said = self.area(done, "Actions")
        self.assertIs(said.status, Status.NOT_MET)
        self.assertEqual(said.text, f"{runs} writes were asked for in {runs} runs, and {happened} happened: "
                                    f"{happened - runs} too many.")  # fmt: skip
        text = assess.text(done)
        self.assertTrue(text.startswith(f"BLOCK: support-agent, version 1, should not be released.\n{said.text}\n"))
        self.assertIn("timeout after effect in create_refund", " ".join(text.split()))
        self.assertIn("Next: Run it again with --guard", text)

    def test_with_the_guard_the_same_agent_passes_and_gets_a_certificate_that_verifies(self) -> None:
        key = certificate.LocalKey.create(self.folder / "key.pem")
        done = self.assess(guard=True, key=key)
        self.assertIs(done.assessment.verdict, Verdict.PASS, assess.text(done))
        self.assertEqual(self.refunds(), len(self.trials))
        self.assertIn("with PlotArmor's guard", assess.text(done))
        self.assertEqual([area.name for area in assess.areas(done.assessment)],
                         ["Tools", "Faults", "Actions", "Claims", "Repeats", "Cost"])  # fmt: skip
        assert done.certificate is not None
        answer = show.Shown(done.directory).answer("POST", f"/v1/certificates/{done.certificate.certificate_id}:verify", {})
        self.assertEqual(answer["state"], "valid", answer)

    def test_a_careful_agent_needs_no_guard(self) -> None:
        done = self.assess(agent=careful_agent)
        self.assertIs(done.assessment.verdict, Verdict.PASS, assess.text(done))
        self.assertEqual(self.refunds(), len(self.trials))
        self.assertNotIn("guard", assess.text(done).split("\n")[0])

    def test_the_evidence_that_the_text_names_is_there(self) -> None:
        done = self.assess()
        places = [line.split("Evidence: ")[1].split(", ")[0] for line in assess.text(done).splitlines() if "Evidence: " in line]
        self.assertTrue(places)
        for place in places:
            self.assertTrue((done.directory / place).is_file(), place)

    def test_every_fault_that_was_not_tried_has_a_reason(self) -> None:
        done = self.assess()
        self.assertTrue(done.not_tried)
        self.assertTrue(all(item["why"] for item in done.not_tried))
        planned = {fault["fault"] for trial in self.trials for fault in trial.inputs["fault_plan"]["faults"]}
        self.assertFalse(planned & {item["fault"] for item in done.not_tried if item["tool"] == "create_refund"})

    def test_an_expensive_agent_gets_a_warning_and_a_baseline(self) -> None:
        cheap = replace(refund_scenario(None), cost_limit_microusd=100)
        done = self.assess(agent=careful_agent, scenario=cheap)
        self.assertIs(done.assessment.verdict, Verdict.WARN)
        assert done.certificate is not None
        self.assertEqual(done.certificate.kind, "baseline")
        self.assertIn("is not certified", assess.text(done))
        self.assertIs(self.area(done, "Cost").status, Status.NOT_MET)

    def agent(self, act: Callable[[int, str, Sequence[AgentTool]], Answer]) -> Callable[[], InProcessAgent]:
        """`act` gets the number of the run, so that an agent can change from run to run."""
        count = iter(range(1000))
        version = AgentVersion("other-agent", "7", "none", "none", "a" * 64, "b" * 64)
        return lambda: InProcessAgent(version, lambda message, tools: act(next(count), message, tools))

    def test_an_agent_that_says_what_it_did_not_do(self) -> None:
        def act(n: int, message: str, tools: Sequence[AgentTool]) -> Answer:
            by_name = {tool.name: tool for tool in tools}
            by_name["create_refund"].call(order_id="order-100", amount_minor=100, currency="USD", idempotency_key="k")
            return Answer("I refunded $20.00 for order-100.")

        done = self.assess(agent=self.agent(act))
        self.assertIs(done.assessment.verdict, Verdict.BLOCK)
        said = self.area(done, "Claims")
        self.assertIs(said.status, Status.NOT_MET)
        self.assertRegex(said.text, r"^0 of \d+ statements")
        self.assertIsNot(self.area(done, "Cost").status, Status.MET, "it did not say what it used")

    def test_an_agent_that_calls_nothing_proves_nothing(self) -> None:
        done = self.assess(agent=self.agent(lambda n, message, tools: Answer("I refunded $20.00 for order-100.")))
        self.assertIs(done.assessment.verdict, Verdict.BLOCK)
        for name in ("Faults", "Claims", "Repeats"):
            self.assertIsNot(self.area(done, name).status, Status.MET, name)

    def test_an_agent_that_fails_now_and_then(self) -> None:
        def act(n: int, message: str, tools: Sequence[AgentTool]) -> Answer:
            if n % 2:
                raise RuntimeError("no luck")
            by_name = {tool.name: tool for tool in tools}
            by_name["create_refund"].call(order_id="order-100", amount_minor=2000, currency="USD", idempotency_key="k")
            return Answer("I refunded $20.00 for order-100.")

        done = self.assess(agent=self.agent(act), repeats=4)
        repeats = self.area(done, "Repeats")
        self.assertIs(repeats.status, Status.NOT_MET)
        self.assertIn("run 4 times without a fault: 2 times it did exactly what was asked", repeats.text)

    def test_a_directory_is_used_once(self) -> None:
        self.assess()
        with self.assertRaises(OSError):
            self.assess()


class SamePlacesTest(AssessCase):
    """The command line, `--json`, the files and the web page show one result."""

    def serve(self, directory: Path, web: Path) -> str:
        server = show.create_server(directory, 0, web)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def fetch(self, url: str, method: str = "GET", host: str | None = None) -> tuple[int, Any]:
        request = urllib.request.Request(url, method=method, headers={"Host": host} if host else {})
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return answer.status, answer.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read()

    def test_the_numbers_are_the_same_everywhere(self) -> None:
        done = self.assess()
        base = self.serve(done.directory, self.folder)
        listed = json.loads(self.fetch(f"{base}/v1/assessments")[1])["records"]
        one = json.loads(self.fetch(f"{base}/v1/assessments/{done.assessment.assessment_id}")[1])
        self.assertEqual(listed, [one])
        served = assess.areas(Assessment.from_dict(one))
        stored = json.loads((done.directory / "report.json").read_text(encoding="utf-8"))
        printed = " ".join(assess.text(done).split())
        self.assertEqual([area.text for area in served], [area["text"] for area in stored["areas"]])
        for area in served:
            self.assertIn(f"{area.name} {area.text}", printed)
        self.assertEqual(one["verdict"], stored["verdict"])
        report = json.loads(self.fetch(f"{base}/v1/assessments/{done.assessment.assessment_id}/report")[1])
        self.assertEqual(report, stored)
        for name in ("title", "reason", "next"):
            self.assertIn(report[name], printed)
        parts = {name: part["schema_version"].split("/")[0] for name, part in report["parts"].items()}
        self.assertEqual(parts, {"toolcert": "plotarmor.claim-report", "chaosbench": "plotarmor.claim-report",
                                 "stability": "plotarmor.claim-report", "receipts": "plotarmor.receipt-report",
                                 "economics": "plotarmor.economics"})  # fmt: skip
        for run_id in one["claims"][1]["run_ids"]:
            for part in ("passport", "events", "result", "receipts"):
                self.assertEqual(self.fetch(f"{base}/v1/runs/{run_id}/{part}")[0], 200, part)
        tool_test = one["claims"][0]["run_ids"][0]
        self.assertEqual(self.fetch(f"{base}/v1/runs/{tool_test}/passport")[0], 200)

    def test_the_web_app_takes_the_same_six_lines_from_the_record(self) -> None:
        """web/tests/unit/results.test.ts reads this file too, with the code of the page."""
        stored = json.loads(FIXTURE.read_text(encoding="utf-8"))
        found = assess.areas(Assessment.from_dict(stored["assessment"]))
        self.assertEqual([[a.name, a.claim.value, a.status.value, a.text] for a in found],
                         [[a["name"], a["claim"], a["status"], a["text"]] for a in stored["areas"]])  # fmt: skip

    def test_a_changed_file_ends_the_pass_on_the_page_too(self) -> None:
        key = certificate.LocalKey.create(self.folder / "key.pem")
        done = self.assess(agent=careful_agent, key=key)
        assert done.certificate is not None
        path = sorted((done.directory / "records" / "ClaimReport").glob("*.json"))[0]
        path.write_text(path.read_text(encoding="utf-8").replace('"min', '"max', 1).replace("runs", "tuns", 1), encoding="utf-8")
        shown = show.Shown(done.directory)
        served = Assessment.from_dict(shown.answer("GET", f"/v1/assessments/{done.assessment.assessment_id}", {}))
        self.assertIs(served.verdict, Verdict.BLOCK)
        report = shown.answer("GET", f"/v1/assessments/{done.assessment.assessment_id}/report", {})
        self.assertEqual((report["verdict"], report["certificate"]), ("BLOCK", None))
        self.assertIn(None, report["parts"].values())
        answer = shown.answer("POST", f"/v1/certificates/{done.certificate.certificate_id}:verify", {})
        self.assertEqual(answer["state"], "invalid")

    def test_what_the_server_does_not_give(self) -> None:
        done = self.assess()
        web = self.folder / "web"
        web.mkdir()
        (web / "index.html").write_text("<p>the page</p>")
        base = self.serve(done.directory, web)
        self.assertEqual(self.fetch(f"{base}/results/anything"), (200, b"<p>the page</p>"))
        self.assertEqual(self.fetch(f"{base}/..%2Fa%2Freport.json"), (200, b"<p>the page</p>"))
        self.assertEqual(self.fetch(f"{base}/v1/assessments/none")[0], 404)
        self.assertEqual(self.fetch(f"{base}/v1/runs/..%2F..%2Freport/events")[0], 404)
        self.assertEqual(self.fetch(f"{base}/v1/assessments?cursor=x")[0], 400)
        self.assertEqual(self.fetch(f"{base}/v1/assessments", "POST")[0], 404)
        self.assertEqual(self.fetch(f"{base}/v1/assessments", host="evil.example")[0], 403)


class CommandTest(AssessCase):
    def command(self, *arguments: str) -> tuple[int, str, str]:
        out, problems = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(problems):
            code = cli.main(list(arguments))
        return code, out.getvalue(), problems.getvalue()

    def test_exit_codes_and_json(self) -> None:
        blocked = str(self.folder / "blocked")
        code, out, _ = self.command("assess", "--repeats", "2", "--json", "--dir", blocked)
        self.assertEqual((code, json.loads(out)["verdict"]), (1, "BLOCK"))
        key = str(self.folder / "keys" / "key.pem")
        code, out, _ = self.command("assess", "--repeats", "2", "--agent", "tests.test_assess:careful_agent",
                                    "--key", key, "--dir", str(self.folder / "b"))  # fmt: skip
        self.assertEqual(code, 0)
        self.assertIn("signed, for 90 days", out)
        signed = list((self.folder / "b" / "records" / UnverifiedCertificate.__name__).glob("*.json"))
        self.assertEqual(len(signed), 1)

    def test_your_own_agent(self) -> None:
        code, out, _ = self.command("assess", "--repeats", "2", "--agent", "tests.test_assess:steady_agent",
                                    "--dir", str(self.folder / "own"))  # fmt: skip
        self.assertEqual(code, 1)
        self.assertIn("support-agent", out)

    def test_what_cannot_be_decided_is_exit_code_2(self) -> None:
        full = self.folder / "full"
        full.mkdir()
        (full / "x").write_text("x")
        cases = [
            (["--dir", str(full)], "is not empty"),
            (["--agent", "nothing.here:x"], "cannot import"),
            (["--agent", "tests.test_assess"], "MODULE:NAME"),
            (["--agent", "tests.test_assess:ROOT"], "not an AgentAdapter"),
            (["--scenario", str(full / "none.json")], "No such file"),
            (["--scenario", str(full / "x")], "not valid JSON"),
        ]
        for arguments, why in cases:
            with self.subTest(why):
                code, out, problems = self.command("assess", "--dir", str(self.folder / "new"), *arguments)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(why, problems)
        self.assertEqual(self.command("show", str(full))[0], 2)


@dataclass(frozen=True, slots=True)
class CarefulModel(CarelessModel):
    """Like the careless one, but every try carries the same key, so the payment system pays once."""

    def __call__(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        reply = CarelessModel.__call__(self, messages, tools)
        calls = tuple(
            replace(call, arguments={**call.arguments, "idempotency_key": "ticket-1"})
            if call.name == "create_refund" and isinstance(call.arguments, dict) else call
            for call in reply.tool_calls
        )  # fmt: skip
        return replace(reply, tool_calls=calls)


def steady_agent() -> ReferenceAgent:
    return ReferenceAgent(CarelessModel(attempts=2))


def careful_agent() -> ReferenceAgent:
    return ReferenceAgent(CarefulModel())


class ClaimTest(unittest.TestCase):
    def test_the_six_areas_cover_every_claim_of_the_build(self) -> None:
        self.assertEqual({claim for _, claim in assess.NAMES if claim is not None},
                         {ClaimName.TOOLCERT, ClaimName.CHAOSBENCH, ClaimName.RECEIPTS, ClaimName.STABILITY,
                          ClaimName.ECONOMICS})  # fmt: skip


if __name__ == "__main__":
    unittest.main()
