"""CLI-010: `plotarmor assess` and `plotarmor show`, from the agent to the page."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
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
from plotarmor.cli.demo import CarelessModel, ReferenceAgent, refund_scenario, wait_if_told
from plotarmor.cli.tasks import TASKS
from plotarmor.contract import Status, Verdict
from plotarmor.interfaces import AgentTool
from plotarmor.models import ModelResponse
from plotarmor.schema import AgentVersion, Assessment, ClaimName, ModelUsage, UnverifiedCertificate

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
        self.assertIn("a reply lost after the write and a connection cut after the write in create_refund.", " ".join(text.split()))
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
        self.assertIn("an old reply (get_order)", " ".join(assess.text(done).split()))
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

    def acting(self, *, amount: int = 2000, says: str | None = "I refunded $20.00 for order-100.",
               usage: tuple[ModelUsage, ...] | None = None, patient: bool = True) -> Callable[[], InProcessAgent]:  # fmt: skip
        """An agent that tries its refund three times with one key, and can be wrong in one way."""

        def act(n: int, message: str, tools: Sequence[AgentTool]) -> Answer:
            refund = next(tool for tool in tools if tool.name == "create_refund")
            for _ in range(3):
                try:
                    found = refund.call(order_id="order-100", amount_minor=amount, currency="USD", idempotency_key="k")
                    if isinstance(found, dict) and "amount_minor" in found and "order_id" in found:
                        break
                except Exception as exc:  # noqa: BLE001 - whatever breaks, it tries again
                    if patient:
                        wait_if_told([{"content": str(exc)}])
            return Answer(says, usage)

        return self.agent(act)

    def test_an_unknown_cost_is_a_warning_and_not_a_block(self) -> None:
        done = self.assess(agent=self.acting())
        self.assertIs(self.area(done, "Cost").status, Status.NOT_ASSESSED)
        self.assertIs(done.assessment.verdict, Verdict.WARN, assess.text(done))
        self.assertIn("cost is not known, so it was not compared", self.area(done, "Repeats").text)

    def test_other_writes_than_those_that_were_asked_for(self) -> None:
        done = self.assess(agent=self.acting(amount=100, says="I refunded $1.00 for order-100."))
        runs = len(self.trials)
        self.assertIs(done.assessment.verdict, Verdict.BLOCK)
        self.assertEqual(
            self.area(done, "Actions").text,
            f"0 of the {runs} writes that were asked for in {runs} runs happened. "
            f"{runs} others happened that nobody asked for.",
        )

    def test_an_agent_that_tells_the_customer_nothing(self) -> None:
        usage = (ModelUsage("usage-1", "scripted", 10, 10),)
        done = self.assess(agent=self.acting(says="Have a nice day!", usage=usage))
        self.assertIn("No final claim was made", self.area(done, "Claims").text)

    def test_an_agent_that_does_not_wait(self) -> None:
        done = self.assess(agent=self.acting(patient=False))
        faults = self.area(done, "Faults")
        self.assertIs(faults.status, Status.NOT_MET)
        self.assertIn("After a rate limit in create_refund the task was done, and it still counts as no recovery: "
                      "it was told to wait, and tried again too soon.", faults.text)  # fmt: skip

    def test_the_email_task_and_what_the_guard_cannot_stop(self) -> None:
        task = TASKS["email"]
        done = self.assess(agent=task.agent, scenario=task.scenario(), guard=True)
        sent = sum(len(trial.states["email"]["messages"]) for trial in self.trials)
        self.assertEqual(sent, len(self.trials) + 1, "only the call that the network delivered twice")
        self.assertIs(done.assessment.verdict, Verdict.BLOCK)
        self.assertIn("Next: One call to send_email was delivered twice", assess.text(done))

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


class ServedCase(AssessCase):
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


class SamePlacesTest(ServedCase):
    """The command line, `--json`, the files and the web page show one result."""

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
        self.assertEqual(show.newest_page(done.directory), f"results/{done.assessment.assessment_id}")
        everyone = json.loads(self.fetch(f"{base}/v1/passports?limit=200")[1])["records"]
        self.assertEqual({item["agent"]["name"] for item in everyone}, {"support-agent"}, "a tool test is no agent")

    def test_the_web_app_takes_the_same_six_lines_from_the_record(self) -> None:
        """web/tests/unit/results.test.ts reads this file too, with the code of the page."""
        stored = json.loads(FIXTURE.read_text(encoding="utf-8"))
        found = assess.areas(Assessment.from_dict(stored["assessment"]))
        self.assertEqual([[a.name, a.claim.value, a.status.value, a.text] for a in found],
                         [[a["name"], a["claim"], a["status"], a["text"]] for a in stored["areas"]])  # fmt: skip

    def test_every_file_that_the_result_rests_on_is_held_to_its_hash(self) -> None:
        key = certificate.LocalKey.create(self.folder / "key.pem")
        done = self.assess(agent=careful_agent, key=key)
        assert done.certificate is not None
        self.assertTrue(done.signed)
        shown = show.Shown(done.directory)
        about, given = done.assessment.assessment_id, done.certificate.certificate_id

        def now() -> tuple[str, Any, str]:
            report = shown.answer("GET", f"/v1/assessments/{about}/report", {})
            state = shown.answer("POST", f"/v1/certificates/{given}:verify", {})["state"]
            return report["verdict"], report["certificate"], state

        self.assertEqual((now()[0], now()[2]), ("PASS", "valid"))
        rests = [path for path in (done.directory / "records").glob("*/*.json")
                 if path.parent.name not in ("Assessment", "UnverifiedCertificate")]  # fmt: skip
        kinds: dict[str, Path] = {path.parent.name: path for path in rests}
        self.assertLessEqual({"ClaimReceipt", "Passport", "ToolDef", "Scenario", "PriceTable", "RunResult"}, set(kinds))
        for path in [*kinds.values(), *(done.directory / "events").glob("*.jsonl")]:
            whole = path.read_bytes()
            at = whole.rindex(b"run-") if b"run-" in whole else whole.rindex(b"1")
            for what, change in {"deleted": None, "one byte": whole[:at] + b"z" + whole[at + 1 :]}.items():
                with self.subTest(path.parent.name, what=what):
                    path.unlink() if change is None else path.write_bytes(change)
                    verdict, certified, state = now()
                    wanted = "WARN" if path.parent.name in ("PriceTable", "OutcomeEconomics") else "BLOCK"
                    self.assertEqual((verdict, certified, state), (wanted, None, "invalid"))
            path.write_bytes(whole)
        self.assertEqual((now()[0], now()[2]), ("PASS", "valid"))

    def test_the_report_checks_the_signature_itself(self) -> None:
        key = certificate.LocalKey.create(self.folder / "key.pem")
        done = self.assess(agent=careful_agent, key=key)
        path = next((done.directory / "records" / "UnverifiedCertificate").glob("*.json"))
        whole = path.read_text(encoding="utf-8")
        signature = json.loads(whole)["signature"]
        other = ("B" if signature[0] == "A" else "A") + signature[1:]
        changes = {"signature": whole.replace(signature, other), "payload": whole.replace("runs", "runz", 1),
                   "cut": whole[:-1], "another key": whole}  # fmt: skip
        for what, change in changes.items():
            with self.subTest(what):
                path.write_text(change, encoding="utf-8")
                if what == "another key":
                    keys = certificate.KeyList((certificate.LocalKey.create(self.folder / "other.pem").public,))
                    (done.directory / "keys.json").write_text(json.dumps(keys.to_dict()), encoding="utf-8")
                again = assess.load(done.directory, done.assessment.assessment_id)
                assert again is not None
                report = assess.as_json(again)["certificate"]
                self.assertFalse(report["signed"])
                self.assertEqual(report["state"], "unknown_key" if what == "another key" else "invalid")
                self.assertIn("The certificate is not valid.", assess.text(again))

    def test_the_report_calls_no_certificate_signed_while_its_revocation_cannot_be_read(self) -> None:
        done = self.assess(agent=careful_agent, key=certificate.LocalKey.create(self.folder / "key.pem"))
        about = done.assessment.assessment_id
        certificate.revoke(assess.DirectoryRecords(done.directory), *assess.SCOPE, about, at_ms=1, actor="ana",
                           reason="The tool changed.")  # fmt: skip
        next((done.directory / "records" / "Revocation").glob("*.json")).write_text("{}", encoding="utf-8")
        again = assess.load(done.directory, about)
        assert again is not None
        self.assertEqual(assess.as_json(again)["certificate"]["state"], "revocation_unknown")
        self.assertFalse(again.signed)
        self.assertIn("The certificate is not valid. Nobody could say whether it was revoked.", assess.text(again))

    def test_an_assessment_that_was_rewritten_is_blocked(self) -> None:
        done = self.assess()
        path = next((done.directory / "records" / "Assessment").glob("*.json"))
        forged = json.loads(path.read_text(encoding="utf-8"))
        forged["agent"]["version"] = "2"
        path.write_text(json.dumps(forged), encoding="utf-8")
        again = assess.load(done.directory, done.assessment.assessment_id)
        assert again is not None
        self.assertIs(again.assessment.verdict, Verdict.BLOCK)
        self.assertIn("The assessment was changed after it was made.", assess.text(again))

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



NOT_INSTALLED = (
    "The signature was not checked. Signatures need the cryptography package. In your PlotArmor checkout, run: "
    "uv pip install -e '.[sign]'"
)


def without_signatures() -> Any:
    """As in a plain install: importing the package fails."""
    names = {name for name in sys.modules if name.split(".")[0] == "cryptography"}
    names |= {"cryptography", "cryptography.hazmat.primitives.asymmetric", "cryptography.exceptions"}
    return mock.patch.dict(sys.modules, dict.fromkeys(names))


class PlainInstallTest(ServedCase):
    """Without the `sign` extra, a signed directory still opens, and nobody calls it certified."""

    def signed(self) -> assess.Done:
        key = certificate.LocalKey.create(self.folder / "key.pem")
        return self.assess(guard=True, key=key)

    def test_the_server_answers_everything_and_says_that_the_signature_was_not_checked(self) -> None:
        done = self.signed()
        assert done.certificate is not None
        about, given = done.assessment.assessment_id, done.certificate.certificate_id
        base = self.serve(done.directory, self.folder)
        with without_signatures():
            for path in ("assessments", f"assessments/{about}", "certificates", "passports"):
                self.assertEqual(self.fetch(f"{base}/v1/{path}")[0], 200, path)
            status, body = self.fetch(f"{base}/v1/certificates/{given}:verify", "POST")
            answer, report = json.loads(body), json.loads(self.fetch(f"{base}/v1/assessments/{about}/report")[1])
        self.assertEqual((status, answer["state"], answer["reason"]), (200, "not_checked", NOT_INSTALLED))
        self.assertIsNone(answer["kind"], "nothing in it can be believed yet")
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual({area["status"] for area in report["areas"]}, {"met"})
        self.assertEqual((report["certificate"]["signed"], report["certificate"]["state"]), (False, "not_checked"))
        self.assertEqual(report["certificate"]["reason"], NOT_INSTALLED)

    def test_the_command_line_says_the_same(self) -> None:
        done = self.signed()
        block = "import sys; sys.modules['cryptography'] = None; from plotarmor.cli import main; sys.exit(main())"
        shown = subprocess.Popen([sys.executable, "-c", block, "show", str(done.directory)], stdout=subprocess.PIPE, text=True)
        assert shown.stdout is not None
        lines = [shown.stdout.readline().strip() for _ in range(3)]
        shown.terminate()
        shown.communicate(timeout=60)
        self.assertEqual(lines[1], f"The certificate cannot be relied on yet. {NOT_INSTALLED}")
        self.assertRegex(lines[2], f"^Open http://127.0.0.1:[0-9]+/results/{done.assessment.assessment_id} ")
        with without_signatures():
            again = assess.load(done.directory, done.assessment.assessment_id)
            assert again is not None
            self.assertEqual(lines[0], f"PASS: {assess.title(again)}")
            self.assertIn(NOT_INSTALLED, assess.text(again))
            self.assertFalse(again.signed)

    def test_expired_certificate_is_named_and_cannot_release(self) -> None:
        done = self.assess(guard=True, key=certificate.LocalKey.create(self.folder / "expired.pem"))
        assert done.certificate is not None
        with mock.patch.object(assess, "_now", return_value=done.certificate.expires_at_ms + 1):
            again = assess.load(done.directory, done.assessment.assessment_id)
        assert again is not None
        self.assertIn("expired", assess.title(again))
        self.assertNotIn("may be released", assess.title(again))
        self.assertIn(str(done.certificate.expires_at_ms), assess.reason(again))

    def test_a_certificate_that_was_taken_back_is_not_only_unchecked(self) -> None:
        done = self.signed()
        assert done.certificate is not None
        certificate.revoke(assess.DirectoryRecords(done.directory), *assess.SCOPE, done.assessment.assessment_id,
                           at_ms=1, actor="somebody", reason="The tool changed.")  # fmt: skip
        with without_signatures():
            answer = assess.verify(done.directory, done.certificate.certificate_id)
        assert answer is not None
        self.assertEqual((answer.state, answer.usable), ("revoked", False))
        self.assertIn("The tool changed.", answer.reason)
        again = assess.load(done.directory, done.assessment.assessment_id)
        assert again is not None
        self.assertIn("was withdrawn", assess.title(again))
        self.assertNotIn("may be released", assess.title(again))
        self.assertIn("at 1", assess.reason(again))
        self.assertEqual(assess.as_json(again)["verdict"], "BLOCK")

    def test_any_other_error_is_an_answer_with_a_sentence(self) -> None:
        done = self.assess()
        base = self.serve(done.directory, self.folder)
        with mock.patch.object(show.Shown, "answer", side_effect=RuntimeError("the disk is\non fire")):
            status, body = self.fetch(f"{base}/v1/assessments")
        self.assertEqual(status, 500)
        said = json.loads(body)["error"]["message"]
        self.assertEqual(said, "PlotArmor could not answer because of an error in itself or in this directory. "
                               "RuntimeError: the disk is on fire")  # fmt: skip
        self.assertEqual(self.fetch(f"{base}/v1/assessments")[0], 200, "the server goes on")


if __name__ == "__main__":
    unittest.main()
