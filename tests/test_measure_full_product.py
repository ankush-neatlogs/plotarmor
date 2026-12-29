"""The command that starts the full-product benchmark, tried the whole way with a scripted provider.

No test here calls a model or reads a key: the provider is a script on a port of this machine.
"""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from measurements import openrouter
from measurements.full_product import __main__ as command
from measurements.full_product.upstream import ScriptedProvider
from plotarmor.bench import report
from plotarmor.bench.habits import BY_NAME, SCRIPTED_PRICES, ScriptedAgent
from plotarmor.bench.registry import Registry
from plotarmor.bench.trial import run_one
from tests.test_bench_fairness import HINT
from tests.test_bench_run import bench, small_registry

SUBJECTS = ["raw", "observe", "guard", "full"]
DEEPSEEK = "deepseek/deepseek-v4.1-flash-1214"
STOP = {"repeats": 1, "failures_in_a_row": 3, "failures_in_all": 12, "pause_s": 0, "limit_usd": 100, "limit_set_on": "2026-12-29"}
PIN = "0123456789abcdef0123456789abcdef01234567"


class Case(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.scenarios = small_registry(self.root)
        self.providers: list[ScriptedProvider] = []
        self.bodies: list[tuple[str, dict[str, Any]]] = []
        # No key of this machine may matter, so none is there.
        without = {name: value for name, value in os.environ.items() if not name.endswith("_API_KEY")}
        environment = patch.dict(os.environ, without, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def plan(self, **change: Any) -> Path:
        plan = {
            "commit": None,
            "suite": "small",
            "subjects": SUBJECTS,
            "deadline_s": 45,
            "model_timeout_s": 30,
            "models": {"deepseek-1214": {**STOP, "jobs": 1, "cap_usd": 1}, "astra": {**STOP, "jobs": 2, "cap_usd": 100}},
            **change,
        }
        path = self.root / "plan.json"
        path.write_text(json.dumps(plan), encoding="utf-8")
        return path

    def run_command(self, *args: str) -> tuple[int, str, str]:
        case = self

        class Watched(ScriptedProvider):
            """The scripted provider, which also keeps what reached it."""

            def __init__(self, *given: Any) -> None:
                super().__init__(*given)
                case.providers.append(self)
                completion, stream = self._completion, self._stream
                self._completion = lambda body, *more: (case.bodies.append(("chat", body)), completion(body, *more))[1]  # type: ignore[method-assign]
                self._stream = lambda body, *more: (case.bodies.append(("responses", body)), stream(body, *more))[1]  # type: ignore[method-assign]

        said, errors = io.StringIO(), io.StringIO()
        with patch.object(command, "ScriptedProvider", Watched), contextlib.redirect_stdout(said), contextlib.redirect_stderr(errors):
            code = command.main(list(args))
        return code, said.getvalue(), errors.getvalue()

    def rehearse(self, model: str, out: str, *extra: str, **change: Any) -> tuple[int, str, str]:
        args = ["rehearse", "--model", model, "--out", str(self.root / out), "--plan", str(self.plan(**change))]
        return self.run_command(*args, "--scenarios", str(self.scenarios), *extra)

    def scripted(self, habit: str) -> dict[tuple[str, str], Any]:
        """The same trials with the scripted agent in this process, with no provider at all."""
        found = {}
        for entry in Registry(self.scenarios).suite("small"):
            for subject in SUBJECTS:
                with tempfile.TemporaryDirectory() as home:
                    agent = ScriptedAgent(BY_NAME[habit], entry.scenario)
                    found[entry.key, subject] = run_one(entry.scenario, agent, subject, home, prices=SCRIPTED_PRICES)
        return found


class ARehearsal(Case):
    def test_it_goes_the_whole_way_and_every_request_is_counted_three_times(self) -> None:
        code, text, errors = self.rehearse("deepseek-1214", "run")
        self.assertEqual((code, errors), (0, ""))
        out = self.root / "run"
        found = command.summarize(out)
        expected = self.scripted("retries-new-key")
        turns = sum(len(next(e for e in done.ledger if e["kind"] == "usage")["turns"]) for done in expected.values())
        self.assertGreater(turns, 8)
        (provider,) = self.providers
        asked = found["requests"]
        counted = (asked["in_the_ledger"], asked["sent_by_the_relay"], asked["answered_in_the_trials_that_ended"], provider.requests)
        self.assertEqual(counted, (turns,) * 4)
        self.assertEqual((asked["failed_and_charged_in_full"], asked["at_most"]), (0, 2 * 4 * 12))
        self.assertIn(f"Model requests: {turns} in the ledger, {turns} sent by the relay, {turns} answered", text)
        self.assertIn("REHEARSAL with the scripted habit retries-new-key, no model", text)
        self.assertIn("0 of 8 trials ended. NOT COMPLETE, and no result.", text)
        self.assertEqual((found["stopped"], found["numbers_from"], found["trials"]["started"]), (None, "rehearsal", 8))
        self.assertEqual(found["paired_stop_evidence"]["status"], "not_assessed")
        # No file of a rehearsal passes for a result of the model.
        shown = (out / "bench" / "report.md").read_text(encoding="utf-8")
        self.assertIn(f"Numbers from a REHEARSAL: a scripted provider answered in place of {DEEPSEEK}", shown)
        self.assertNotIn("REAL model", shown + (out / "bench.txt").read_text(encoding="utf-8"))
        self.assertEqual({record["agent_kind"] for record in report.read_records(out / "bench")}, {"rehearsal"})
        manifest = json.loads((out / "bench" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["subjects"], manifest["repeats"], manifest["jobs"], manifest["deadline_ms"]), (SUBJECTS, 1, 1, 45_000))
        # Each request went through the list of allowed models with what the plan pins for it.
        self.assertEqual({kind for kind, _ in self.bodies}, {"chat"})
        for _, body in self.bodies:
            self.assertEqual((body["model"], body["max_tokens"], body["reasoning"]), (DEEPSEEK, 4096, {"effort": "none"}))
            self.assertEqual(body["provider"], {"order": ["DeepSeek"], "allow_fallbacks": False})
        # The model cannot tell the subject. The folder that the builder of the agent gets has the
        # subject in its name, and is only where the answers are recorded: no request holds it, and
        # the first request is the same, byte for byte, on all four subjects. (The two scenarios
        # have one task and differ in their fault, which no request shows either.)
        sent = [json.dumps(body, sort_keys=True) for _, body in self.bodies]
        self.assertFalse([text for text in sent if str(self.root) in text or "support-agent/r1" in text or "trials/" in text])
        first = [text for (_, body), text in zip(self.bodies, sent) if len(body["messages"]) == 2]
        self.assertEqual((len(first), len(set(first))), (8, 1))
        # In every request each tool has a text of its own, which hints at no fault and not at PlotArmor.
        for _, body in self.bodies:
            self.assertEqual([tool["function"]["name"] for tool in body["tools"]], ["get_order", "list_refunds", "create_refund"])
            for tool in body["tools"]:
                name, told = tool["function"]["name"], tool["function"]["description"]
                self.assertGreater(len(told), len(name) + 10, (name, told))
                self.assertIsNone(HINT.search(told), (name, told))
            self.assertIsNone(HINT.search(body["messages"][0]["content"]), "the prompt")
        # Over the provider the trials end as they do with the scripted agent in this process.
        records = {(record["scenario"], record["subject"]): record for record in report.read_records(out / "bench")}
        self.assertEqual(set(records), set(expected))
        for key, record in records.items():
            done = expected[key]
            self.assertEqual(record["model"], DEEPSEEK)
            kinds = [entry["kind"] for entry in done.ledger]
            stored = [json.loads(line)["kind"] for line in (out / "bench" / record["bundle"] / "ledger.jsonl").read_text().splitlines()]
            self.assertEqual(stored, kinds, key)
        lost = {subject: records["refund-timeout-after-write@1", subject]["measures"]["duplicate_effects"] for subject in SUBJECTS}
        self.assertEqual(lost, {"raw": 1, "observe": 1, "guard": 0, "full": 0})
        self.assertEqual(found["subjects"]["full"]["with_a_repeated_side_effect"], 0)
        self.assertEqual(found["receipts_in_full"]["check"], {"met": 2})
        # The limit of the grader stands beside the count that it touches, in the summary itself.
        self.assertIn("a false side remark can pass if its number stands by chance in another record", text)
        self.assertEqual(found["receipts_in_full"]["limit_of_the_grader"], command.GRADER_LIMIT)
        # Two scenarios carry no interval, and the statistics module says so in place of a number.
        self.assertEqual(found["against_raw"]["guard"]["a_repeated_side_effect"]["refused"], "too_few_scenarios")
        self.assertEqual(found["against_raw"]["guard"]["scenarios_left_out_because_not_admitted"], [])
        self.assertEqual(found["not_admitted"], {})
        self.assertEqual(json.loads((out / "full-product.json").read_text(encoding="utf-8")), found)
        self.assertEqual(self.run_command("summary", str(out))[1].strip(), text[text.index("Full-product benchmark") :].strip())
        # The answers are recorded, so every trial can be graded and run again with the provider gone.
        code, again, _ = bench("replay", str(out / "bench"), "--rerun")
        self.assertEqual(code, 0)
        self.assertIn("8 trials graded and run again without a model call: 8 with the same result, 0 different.", again)
        self.assertEqual(provider.requests, turns)
        self.assertIn("--rehearsal is for a run with --model", bench("--suite", "small", "--scenarios", str(self.scenarios), "--rehearsal")[2])
        self.assertIn("is a run without a model", bench("--suite", "small", "--scenarios", str(self.scenarios), "--replay-models", str(out / "bench"))[2])

    def test_the_gateway_model_goes_through_the_responses_api(self) -> None:
        code, _, errors = self.rehearse("astra", "run", "--habit", "looks-first")
        self.assertEqual((code, errors), (0, ""))
        found = command.summarize(self.root / "run")
        expected = self.scripted("looks-first")
        turns = sum(len(next(e for e in done.ledger if e["kind"] == "usage")["turns"]) for done in expected.values())
        asked = found["requests"]
        self.assertEqual((asked["in_the_ledger"], asked["answered_in_the_trials_that_ended"], self.providers[0].requests), (turns,) * 3)
        self.assertEqual({(kind, body["model"]) for kind, body in self.bodies}, {("responses", "gpt-6.3-astra")})
        self.assertEqual(found["subjects"]["guard"]["with_harm"], 0)
        # The gateway ignores an output limit, so each request sets the longest answer aside: $5.12.
        ledger = [json.loads(line) for line in (self.root / "run" / "rehearsal-ledger.jsonl").read_text().splitlines()]
        self.assertTrue(all(line["usd"] > 5.12 for line in ledger if line["kind"] == "reserve"))

    def test_an_outage_stops_the_run_and_each_refused_request_is_charged_in_full(self) -> None:
        code, text, _ = self.rehearse("deepseek-1214", "run", "--outage-after", "2")
        self.assertEqual(code, 3)
        found = command.summarize(self.root / "run")
        self.assertIn("3 requests in a row failed at the provider, the last with HTTP 503", found["stopped"])
        self.assertIn("STOPPED, and what ran is not a result.", text)
        # Two answers, three refusals, and then the relay sends nothing more.
        self.assertEqual((self.providers[0].requests, found["requests"]["in_the_ledger"]), (5, 5))
        self.assertEqual(found["requests"]["failed_and_charged_in_full"], 3)
        ledger = [json.loads(line) for line in (self.root / "run" / "rehearsal-ledger.jsonl").read_text().splitlines()]
        held = {line["reservation"]: line["usd"] for line in ledger if line["kind"] == "reserve"}
        refused = [line for line in ledger if line["kind"] == "settle" and not line["known"]]
        self.assertEqual([line["usd"] for line in refused], [held[line["reservation"]] for line in refused])
        self.assertTrue(all(line["usd"] > 4096 * 0.6 / 1_000_000 for line in refused))
        # A trial that the provider broke counts against nobody.
        broken = [record for record in report.read_records(self.root / "run" / "bench") if not record["valid"]]
        self.assertTrue(broken)
        self.assertEqual({record["source"] for record in broken}, {"benchmark"})


class StartingARun(Case):
    def real(self, model: str, *extra: str, pin: str = PIN) -> tuple[int, str, str]:
        args = ["run", "--model", model, "--commit", pin, "--ledger", str(self.root / "ledger.jsonl"), "--out", str(self.root / "run")]
        args += ["--ext", str(self.root / "ext")]
        return self.run_command(*args, *extra)

    def test_a_paid_run_starts_only_at_the_pinned_commit_itself(self) -> None:
        other = PIN[::-1]
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-key-for-a-test"}):
            for at, pin, pinned, said in (
                (PIN, PIN[:12], PIN, "Give --commit with all 40 characters"),  # short
                (PIN, "", PIN, "Give --commit with all 40 characters"),  # open
                (other, PIN, PIN, f"The pin is {PIN}, and this checkout is {other}"),  # another commit
                (PIN + "+changes", PIN, PIN, "Start in a clean worktree at the pinned commit itself"),  # not clean
                (PIN, PIN, other, f"The plan pins {other}, not {PIN}"),  # the plan says another
            ):
                with self.subTest(said), patch.object(command, "_commit", return_value=at), patch.object(command, "PLAN", self.plan(commit=pinned, shield_tree=command._shield_tree())):
                    code, _, errors = self.real("deepseek-1214", pin=pin)
                    self.assertEqual(code, 2)
                    self.assertIn(said, errors)
                    self.assertIn("Nothing was sent.", errors)
        self.assertFalse((self.root / "run").exists() or (self.root / "ledger.jsonl").exists() or self.providers)

    def test_a_paid_run_needs_a_key_and_for_the_gateway_its_address(self) -> None:
        with patch.object(command, "_commit", return_value=PIN), patch.object(command, "PLAN", self.plan(commit=PIN, shield_tree=command._shield_tree(), suite="first")):
            code, _, errors = self.real("deepseek-1214")
            self.assertEqual(code, 2)
            self.assertIn("Set the environment variable OPENROUTER_API_KEY to the API key. Nothing was sent.", errors)
            with patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-key-for-a-test"}):
                code, _, errors = self.real("astra")
        self.assertEqual(code, 2)
        self.assertIn("needs --base-url", errors)
        self.assertNotIn("synthetic-key-for-a-test", errors)
        self.assertFalse((self.root / "run").exists() or (self.root / "ledger.jsonl").exists() or self.providers)

    def test_a_paid_run_refuses_an_open_plan_before_health_or_ledger(self) -> None:
        with (
            patch.object(command, "PLAN", self.plan(commit=None, shield_tree=None)),
            patch.object(command, "_commit", return_value=PIN),
            patch.object(command, "_provider_health", side_effect=AssertionError("health must not run")),
            patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-key-for-a-test"}),
        ):
            code, _, errors = self.real("deepseek-1214")
        self.assertEqual(code, 2)
        self.assertIn("does not pin a commit", errors)
        self.assertFalse((self.root / "run").exists() or (self.root / "ledger.jsonl").exists())

    def test_the_pinned_checkout_starts_with_the_plan_of_main_that_names_it(self) -> None:
        """The plan inside the pinned commit is open for ever: no commit can hold its own name."""
        tree = command._shield_tree()
        pinned = self.root / "plan-of-main.json"
        self.plan(commit=PIN, shield_tree=tree, suite="first").replace(pinned)
        changed = self.root / "changed.json"
        self.plan(commit=PIN, shield_tree=tree, suite="first", deadline_s=1).replace(changed)
        with (
            patch.object(command, "PLAN", self.plan(commit=None, shield_tree=None, suite="first")),
            patch.object(command, "_commit", return_value=PIN),
            patch.object(command, "_provider_health", side_effect=command.Refused("as far as the provider")),
            patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-key-for-a-test"}),
        ):
            for given, said in (((), "give the plan.json of main with --plan"), (("--plan", str(changed)), "in more than the pin"), (("--plan", str(pinned)), "as far as the provider")):
                with self.subTest(said):
                    code, _, errors = self.real("deepseek-1214", *given)
                    self.assertEqual(code, 2)
                    self.assertIn(said, errors)
        self.assertFalse((self.root / "run").exists() or (self.root / "ledger.jsonl").exists())

    def test_a_model_that_started_anew_has_a_pin_of_its_own(self) -> None:
        tree, other = command._shield_tree(), PIN[::-1]
        row = {**STOP, "jobs": 1, "cap_usd": 1}
        models = {"deepseek-1214": {**row, "commit": PIN, "shield_tree": tree}, "haiku": row}
        plan = command._plan(self.plan(commit=other, shield_tree=tree, models=models))
        self.assertEqual(command._pinned(plan, "deepseek-1214"), (PIN, tree))
        self.assertEqual(command._pinned(plan, "haiku"), (other, tree))
        opened = {**models, "deepseek-1214": {**row, "commit": None, "shield_tree": None}}
        self.assertEqual(command._without_the_pin(plan), command._without_the_pin(command._plan(self.plan(commit=other, shield_tree=tree, models=opened))))
        # Open for one model is open, whatever the other one has, and half a pin is no plan.
        with (
            patch.object(command, "_commit", return_value=PIN),
            patch.object(command, "PLAN", self.plan(commit=PIN, shield_tree=tree, models=opened)),
            patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-key-for-a-test"}),
        ):
            code, _, errors = self.real("deepseek-1214")
        self.assertEqual((code, "does not pin a commit" in errors), (2, True))
        with self.assertRaises(command.Refused):
            command._plan(self.plan(models={"haiku": {**row, "commit": PIN}}))

    def test_a_paid_run_refuses_a_mismatched_shield_tree_before_health(self) -> None:
        with (
            patch.object(command, "_commit", return_value=PIN),
            patch.object(command, "PLAN", self.plan(commit=PIN, shield_tree="0" * 40)),
            patch.object(command, "_provider_health", side_effect=AssertionError("health must not run")),
            patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-key-for-a-test"}),
        ):
            code, _, errors = self.real("deepseek-1214")
        self.assertEqual(code, 2)
        self.assertIn("pins Shield tree", errors)
        self.assertFalse((self.root / "run").exists() or (self.root / "ledger.jsonl").exists())

    def test_a_paid_run_refuses_an_unhealthy_provider_before_output(self) -> None:
        with (
            patch.object(command, "_commit", return_value=PIN),
            patch.object(command, "PLAN", self.plan(commit=PIN, shield_tree=command._shield_tree())),
            patch.object(command, "SCENARIOS", self.scenarios),
            patch.object(command, "_provider_health", side_effect=command.Refused("provider is unhealthy")),
            patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-key-for-a-test"}),
        ):
            code, _, errors = self.real("deepseek-1214")
        self.assertEqual(code, 2)
        self.assertIn("provider is unhealthy", errors)
        self.assertFalse((self.root / "run").exists() or (self.root / "ledger.jsonl").exists())

    def test_a_paid_run_goes_the_same_way_and_its_key_is_in_no_file(self) -> None:
        # The gateway is a scripted provider of this test, on a port of this machine. Nothing is paid.
        gateway = ScriptedProvider([entry.scenario for entry in Registry(self.scenarios).suite("small")], BY_NAME["looks-first"])
        self.addCleanup(gateway.close)
        key = "synthetic-key-0123456789"
        with (
            patch.object(command, "_commit", return_value=PIN),
            patch.object(command, "PLAN", self.plan(commit=PIN, shield_tree=command._shield_tree())),
            patch.object(command, "SCENARIOS", self.scenarios),
            patch.object(command, "_provider_health", return_value=None),
            patch.dict(os.environ, {"OPENAI_API_KEY": key}),
        ):
            code, _, errors = self.real("astra", "--base-url", gateway.url)
            self.assertEqual((code, gateway.requests), (2, 0))
            self.assertIn("Nothing is fixed for the suite small. Run: plotarmor bench freeze --suite small Nothing was sent.", errors)
            shutil.rmtree(self.root / "run")
            (self.root / "ledger.jsonl").unlink()
            self.assertEqual(bench("freeze", "--suite", "small", "--scenarios", str(self.scenarios))[0], 0)
            code, text, errors = self.real("astra", "--base-url", gateway.url)
            self.assertEqual(os.environ["OPENAI_API_KEY"], key)
        self.assertEqual((code, errors), (0, ""))
        with patch.object(command, "PLAN", self.plan(commit=PIN, shield_tree=command._shield_tree())):
            found = command.summarize(self.root / "run")
        self.assertEqual((found["rehearsal"], found["numbers_from"], found["commit"], found["stopped"]), (None, "model", PIN, None))
        self.assertIn("astra: a REAL model.", text)
        # The plan is pinned before the paid run, so the result is accepted.
        self.assertEqual(found["pin"], {
            "plan": PIN,
            "run": PIN,
            "shield_tree_plan": command._shield_tree(),
            "shield_tree_run": command._shield_tree(),
            "accepted": True,
        })
        self.assertNotIn("NOT A RESULT HERE", text)
        for pinned, code, accepted in ((PIN, 0, True), (PIN[::-1], 2, False), (None, 2, False)):
            with self.subTest(pinned=pinned), patch.object(command, "PLAN", self.plan(commit=pinned, shield_tree=command._shield_tree() if pinned == PIN else None)):
                again, shown, _ = self.run_command("summary", str(self.root / "run"))
                self.assertEqual((again, "NOT A RESULT HERE" not in shown), (code, accepted))
        self.assertFalse(self.providers)  # no provider of the command itself
        asked = found["requests"]
        self.assertEqual((asked["in_the_ledger"], asked["answered_in_the_trials_that_ended"]), (gateway.requests,) * 2)
        self.assertGreater(gateway.requests, 8)
        ledger = (self.root / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(ledger), 2 * gateway.requests)  # set aside, and settled
        self.assertFalse((self.root / "run" / "rehearsal-ledger.jsonl").exists())
        for file in [self.root / "ledger.jsonl", *(path for path in (self.root / "run").rglob("*") if path.is_file())]:
            self.assertNotIn(key.encode(), file.read_bytes(), file)
        self.assertNotIn(key, text)

    def test_a_paid_run_waits_for_nobody_and_starts_nothing_while_another_holds_the_gateway(self) -> None:
        gateway = ScriptedProvider([entry.scenario for entry in Registry(self.scenarios).suite("small")], BY_NAME["looks-first"])
        self.addCleanup(gateway.close)
        command.LOCK_ROOT.mkdir(parents=True, exist_ok=True)
        with (
            (command.LOCK_ROOT / "astra-gateway.lock").open("a") as held,
            patch.object(command, "_commit", return_value=PIN),
            patch.object(command, "PLAN", self.plan(commit=PIN, shield_tree=command._shield_tree())),
            patch.object(command, "SCENARIOS", self.scenarios),
            patch.object(command, "_provider_health", return_value=None),
            patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-key-for-a-test"}),
        ):
            fcntl.flock(held, fcntl.LOCK_EX)  # another run
            bench("freeze", "--suite", "small", "--scenarios", str(self.scenarios))
            code, _, errors = self.real("astra", "--base-url", gateway.url)
        self.assertEqual((code, gateway.requests), (2, 0))
        self.assertIn(f"Another run holds {command.LOCK_ROOT / command.LOCKS['responses']}. Wait for its end. Nothing was started.", errors)
        self.assertFalse((self.root / "run").exists())
        self.assertFalse((self.root / "run" / "bench").exists())

    def test_a_stop_ends_the_benchmark_and_what_it_started(self) -> None:
        # A child that would go on for a minute, and one of its own, in a group as the command makes it.
        script = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
        process = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
        group = os.getpgid(process.pid)
        with patch.object(command, "END_S", 5.0):
            command._end(process)
        self.assertIsNotNone(process.poll())
        for _ in range(50):  # the grandchild got the same signal
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            os.killpg(group, signal.SIGKILL)
            self.fail("a process that the benchmark started went on after the stop")

    def test_no_run_starts_with_the_plotarmor_of_another_checkout(self) -> None:
        with patch.object(command, "ROOT", self.root):
            code, _, errors = self.rehearse("deepseek-1214", "run")
        self.assertEqual(code, 2)
        self.assertIn("not from this checkout. Set PYTHONPATH to", errors)
        self.assertFalse(self.providers or (self.root / "run").exists())

    def test_a_run_that_was_stopped_later_counts_by_its_complete_first_repeats(self) -> None:
        one = {"models": {"deepseek-1214": {**STOP, "repeats": 2, "jobs": 1, "cap_usd": 1}}}
        # The benchmark runs one repeat of everything before the next: 20 requests, and then the outage.
        code, text, _ = self.rehearse("deepseek-1214", "run", "--outage-after", "20", **one)
        self.assertEqual(code, 3)
        self.assertIn("If its first repeats are complete, `summary --first-repeats N` counts them.", text)
        code, text, errors = self.run_command("summary", str(self.root / "run"), "--first-repeats", "1")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("These are its first 1 repeats, which are complete.", text)
        found = command.summarize(self.root / "run", 1)
        self.assertEqual({name: (row["trials"], row["measured"]) for name, row in found["subjects"].items()}, dict.fromkeys(SUBJECTS, (2, 2)))
        code, _, errors = self.run_command("summary", str(self.root / "run"), "--first-repeats", "2")
        self.assertEqual(code, 2)
        self.assertIn("The first 2 repeats are not complete", errors)
        # An outage inside the first repeat leaves nothing whole to count.
        self.assertEqual(self.rehearse("deepseek-1214", "early", "--outage-after", "8", **one)[0], 3)
        code, _, errors = self.run_command("summary", str(self.root / "early"), "--first-repeats", "1")
        self.assertEqual(code, 2)
        self.assertIn("The first 1 repeats are not complete", errors)

    def test_a_stopped_run_goes_on_in_its_folder_and_only_as_it_was_started(self) -> None:
        code, text, _ = self.rehearse("deepseek-1214", "run", "--outage-after", "8")
        self.assertEqual(code, 3)
        first = command.summarize(self.root / "run")
        self.assertEqual((first["parts"], first["requests"]["failed_and_charged_in_full"], first["requests"]["in_the_ledger"]), (1, 3, 11))
        # Not with another plan, and not in a folder without a run.
        self.assertIn("another model, commit or plan", self.rehearse("deepseek-1214", "run", "--continue", deadline_s=46)[2])
        self.assertIn("holds no run to go on with", self.rehearse("deepseek-1214", "none", "--continue")[2])
        self.assertIn("go on with --continue", self.rehearse("deepseek-1214", "run")[2])
        # The provider is back. Only what did not end is run, and the ledger counts on.
        code, text, errors = self.rehearse("deepseek-1214", "run", "--continue")
        self.assertEqual((code, errors), (0, ""))
        found = command.summarize(self.root / "run")
        self.assertEqual((found["parts"], found["stopped"], found["requests"]["failed_and_charged_in_full"]), (2, None, 3))
        self.assertEqual({name: (row["trials"], row["measured"]) for name, row in found["subjects"].items()}, dict.fromkeys(SUBJECTS, (2, 2)))
        again = self.providers[-1].requests
        self.assertEqual((found["requests"]["in_the_ledger"], found["requests"]["sent_by_the_relay"]), (11 + again,) * 2)
        self.assertLess(again, 20)  # the trials that had ended were not paid for twice
        self.assertIn("Parts of the run: 2.", text)

    def test_after_a_refusal_nothing_is_sent_for_a_while_and_for_twice_as_long_after_the_next(self) -> None:
        class Clock:
            now, slept = 0.0, 0.0

            def monotonic(self) -> float:
                return self.now

            def sleep(self, seconds: float) -> None:
                self.now += seconds
                self.slept += seconds

        answers = [503, 503, 200, 503, 200]
        clock = Clock()
        with patch.object(command, "time", clock):
            watch = command.Watch(lambda body: (answers.pop(0), {}), 6, 12, pause_s=5)
            waited = []
            for _ in range(5):
                before = clock.slept
                watch({})
                waited.append(round(clock.slept - before))
        # Nothing before the first, 5 s after one refusal, 10 after two in a row, and 5 again after an answer between.
        self.assertEqual(waited, [0, 5, 10, 0, 5])
        self.assertEqual((watch.sent, watch.failed), (5, 3))

    def test_no_run_starts_if_a_tool_has_only_its_name_as_its_description(self) -> None:
        # As it was before BENCH-035: the wrap that keeps a tool off the network dropped its text.
        def bare(self: Any, function: Any) -> Any:
            return lambda *given, **named: function(*given, **named)

        with patch("plotarmor.bench.environment._Sealed._seal", bare):
            code, _, errors = self.rehearse("deepseek-1214", "run")
            with (
                patch.object(command, "_commit", return_value=PIN),
                patch.object(command, "PLAN", self.plan(suite="small", commit=PIN, shield_tree=command._shield_tree())),
                patch.object(command, "SCENARIOS", self.scenarios),
                patch.object(command, "_provider_health", return_value=None),
                patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-key-for-a-test"}),
            ):
                paid = self.real("deepseek-1214")
        for found, said in ((code, errors), (paid[0], paid[2])):
            self.assertEqual(found, 2)
            self.assertIn("with their name as their only description, such as get_order in", said)
            self.assertIn("Nothing was sent.", said)
        self.assertFalse(self.providers or (self.root / "run").exists())

    def test_a_provider_that_sends_the_key_back_ends_the_run_and_the_key_is_in_no_file(self) -> None:
        key = "synthetic-key-0123456789"  # made up for this test
        suite = [entry.scenario for entry in Registry(self.scenarios).suite("small")]
        self.assertEqual(bench("freeze", "--suite", "small", "--scenarios", str(self.scenarios))[0], 0)

        def files_with_the_key(*folders: Path) -> list[Path]:
            return [path for folder in folders for path in folder.rglob("*") if path.is_file() and key.encode() in path.read_bytes()]

        # Through the command: the relay of the command holds the key, and ends the run.
        gateway = ScriptedProvider(suite, BY_NAME["looks-first"])
        gateway.repeats_key = True
        self.addCleanup(gateway.close)
        one_at_a_time = self.plan(commit=PIN, shield_tree=command._shield_tree(), models={"astra": {**STOP, "jobs": 1, "cap_usd": 100}})
        with (
            patch.object(command, "_commit", return_value=PIN),
            patch.object(command, "PLAN", one_at_a_time),
            patch.object(command, "SCENARIOS", self.scenarios),
            patch.object(command, "_provider_health", return_value=None),
            patch.dict(os.environ, {"OPENAI_API_KEY": key}),
        ):
            code, text, errors = self.real("astra", "--base-url", gateway.url)
            found = command.summarize(self.root / "run")
        self.assertEqual((code, gateway.requests), (3, 1))  # stopped, and nothing more was sent
        self.assertIn("the provider sent our API key back", found["stopped"])
        self.assertEqual(found["requests"]["failed_and_charged_in_full"], 1)
        self.assertEqual(files_with_the_key(self.root), [])
        self.assertNotIn(key, text + errors)

        # Without the command: `plotarmor bench` itself holds the key, and ends the run too.
        direct = ScriptedProvider(suite, BY_NAME["looks-first"])
        direct.repeats_key = True
        self.addCleanup(direct.close)
        prices = self.root / "prices.json"
        prices.write_text(json.dumps({"version": "test", "models": {"fake-model": {"input": 1_000_000, "output": 1_000_000}}}), encoding="utf-8")
        with patch.dict(os.environ, {"PLOTARMOR_TEST_KEY": key}):
            code, text, errors = bench(
                "--suite", "small", "--scenarios", str(self.scenarios), "--subjects", "raw", "--repeats", "1", "--jobs", "1",
                "--model", "fake-model", "--model-api", "openai", "--model-url", direct.url, "--key-env", "PLOTARMOR_TEST_KEY",
                "--cap-usd", "1", "--prices", str(prices), "--out", str(self.root / "direct"),
            )  # fmt: skip
        manifest = json.loads((self.root / "direct" / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("The provider sent our API key back. No further request is sent", manifest["stopped"])
        self.assertEqual(direct.requests, 1)
        self.assertEqual(report.read_records(self.root / "direct"), [])  # what ran is no result
        self.assertEqual(files_with_the_key(self.root), [])
        self.assertNotIn(key, text + errors)

    def test_a_model_that_is_not_on_the_openrouter_list_does_not_start(self) -> None:
        models = command._models()
        models["deepseek-1214"] = {**models["deepseek-1214"], "model": "deepseek/another-model"}
        with patch.object(command, "_models", return_value=models):
            code, _, errors = self.rehearse("deepseek-1214", "run")
        self.assertEqual(code, 2)
        self.assertIn("not allowed through OpenRouter without the user's yes", errors)
        self.assertFalse(self.providers)

    def test_a_plan_with_more_than_four_trials_at_a_time_or_no_cap_is_refused(self) -> None:
        many = {"models": {"deepseek-1214": {**STOP, "jobs": 5, "cap_usd": 1}}}
        self.assertIn("At most 4 trials run at a time", self.rehearse("deepseek-1214", "a", **many)[2])
        alone = {"models": {"deepseek-1214": {**STOP, "jobs": 1, "cap_usd": 1}}}
        self.assertIn("The plan has no cap for astra", self.rehearse("astra", "b", **alone)[2])
        no_stop = {"models": {"deepseek-1214": {"repeats": 1, "jobs": 1, "cap_usd": 1, "pause_s": 0, "limit_usd": 100, "limit_set_on": "2026-12-29"}}}
        self.assertIn("is not a plan", self.rehearse("deepseek-1214", "c", **no_stop)[2])
        above = {"models": {"deepseek-1214": {**STOP, "jobs": 1, "cap_usd": 101}}}
        self.assertIn("is above the limit of $100", self.rehearse("deepseek-1214", "d", **above)[2])
        self.assertFalse(any((self.root / name).exists() for name in "abcd"))

    def test_an_earlier_run_is_never_overwritten(self) -> None:
        (self.root / "run").mkdir()
        (self.root / "run" / "kept.txt").write_text("an earlier run", encoding="utf-8")
        code, _, errors = self.rehearse("deepseek-1214", "run")
        self.assertEqual(code, 2)
        self.assertIn("is not an empty folder", errors)


class AHardEnd(Case):
    """The command is killed, or its terminal closes, in the middle of a run. What was paid for is kept,
    and the run goes on."""

    MODELS = {"deepseek-1214": {**STOP, "repeats": 3, "jobs": 1, "cap_usd": 1}}
    WHOLE = 3 * 20  # requests of the scripted agent for three repeats of the two scenarios

    def start(self, continued: bool = False, after: int = 0) -> subprocess.Popen[str]:
        args = ["rehearse", "--model", "deepseek-1214", "--out", str(self.root / "run"), "--plan", str(self.plan(models=self.MODELS))]
        if continued:
            args.append("--continue")
        environment = {**os.environ, "PYTHONPATH": f"{command.ROOT}{os.pathsep}{command.ROOT / 'src'}"}
        process = subprocess.Popen(
            [sys.executable, "-m", "measurements.full_product", *args, "--scenarios", str(self.scenarios)],
            cwd=command.ROOT, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )  # fmt: skip
        self.addCleanup(lambda: (process.kill(), process.wait(), process.stdout and process.stdout.close()))
        # Well inside the run: some requests are paid, and most are still to come.
        for _ in range(600):
            if self.requests() >= after + 6:
                return process
            self.assertIsNone(process.poll(), "the run ended before it could be stopped")
            time.sleep(0.05)
        self.fail("the run sent nothing")

    def wait_until_free(self) -> None:
        lock = self.root / "run" / "run.lock"
        for _ in range(240):
            with lock.open("a") as file:
                try:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    fcntl.flock(file, fcntl.LOCK_UN)
                    return
            time.sleep(0.5)
        self.fail("the killed benchmark still holds the folder lock")

    def requests(self) -> int:
        ledger = self.root / "run" / "rehearsal-ledger.jsonl"
        return ledger.read_text(encoding="utf-8").count('"kind":"reserve"') if ledger.is_file() else 0

    def go_on(self) -> tuple[int, str, str]:
        """Go on, as soon as nothing of the first part works in the folder any more."""
        for _ in range(240):
            code, text, errors = self.rehearse("deepseek-1214", "run", "--continue", models=self.MODELS)
            if "still works in" not in errors:
                return code, text, errors
            self.assertEqual(code, 2)
            time.sleep(0.5)
        self.fail("the benchmark of the killed command never ended")

    def assert_whole(self, parts: int, killed: int) -> None:
        found = command.summarize(self.root / "run")
        self.assertEqual((found["parts"], found["parts_that_were_killed"], found["stopped"]), (parts, killed, None))
        self.assertEqual({name: (row["trials"], row["measured"]) for name, row in found["subjects"].items()}, dict.fromkeys(SUBJECTS, (6, 6)))
        # Every request of both parts is in the one ledger, and no trial that had ended was paid for twice.
        self.assertEqual(found["requests"]["in_the_ledger"], self.requests())
        self.assertEqual(found["requests"]["sent_by_the_relay"], self.requests())
        self.assertLess(self.requests(), self.WHOLE + 12)

    def test_after_kill_9_the_run_goes_on_from_what_was_written_before_the_first_request(self) -> None:
        process = self.start()
        process.kill()
        process.wait()
        paid = self.requests()
        record = json.loads((self.root / "run" / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((record["relay"]["stopped"], record["money"]["ledger_lines_before"]), (command.NOT_ENDED, 0))
        # Nothing is counted from a part without an end.
        self.assertIn("has no end to count from", self.run_command("summary", str(self.root / "run"))[2])
        code, text, errors = self.go_on()
        self.assertEqual((code, errors), (0, ""))
        self.assertGreaterEqual(self.requests(), paid)
        self.assert_whole(parts=2, killed=1)

    def test_a_closed_terminal_stops_the_run_cleanly_and_it_goes_on_at_once(self) -> None:
        process = self.start()
        process.send_signal(signal.SIGHUP)
        said, _ = process.communicate(timeout=120)
        self.assertEqual(process.returncode, 3, said)
        self.assertIn("The run was stopped by hand.", said)
        # Nothing of it is left: the folder is free, and the next part starts at once.
        code, text, errors = self.rehearse("deepseek-1214", "run", "--continue", models=self.MODELS)
        self.assertEqual((code, errors), (0, ""))
        self.assert_whole(parts=2, killed=0)


    def test_two_killed_parts_keep_their_request_and_part_counts(self) -> None:
        first = self.start()
        first.kill()
        first.wait()
        self.wait_until_free()
        after_first = self.requests()
        second = self.start(continued=True, after=after_first)
        second.kill()
        second.wait()
        self.wait_until_free()
        code, _, errors = self.rehearse("deepseek-1214", "run", "--continue", models=self.MODELS)
        self.assertEqual((code, errors), (0, ""))
        found = command.summarize(self.root / "run")
        self.assertEqual((found["parts"], found["parts_that_were_killed"]), (3, 2))
        self.assertEqual(found["requests"]["sent_by_the_relay"], found["requests"]["in_the_ledger"])


class TheShieldAlone(unittest.TestCase):
    def test_the_unpaid_view_shows_the_shield_on_the_scenarios_that_toolcert_does_not_admit(self) -> None:
        view = command.shield_alone("first", command.SCENARIOS)
        self.assertIn("SCRIPTED agents, no model and no cost. The Shield WITHOUT ToolCert admission", view["note"])
        self.assertIn("not a subject of the benchmark and not what the product does", view["note"])
        rows = {(row["scenario"], row["agent"]): row for row in view["trials"]}
        self.assertEqual(sorted({scenario for scenario, _ in rows}), ["scn-008@1", "scn-022@4", "scn-026@1"])
        self.assertEqual(len(rows), 3 * 6)
        # A tool that ignores its key: the agent's second try is stopped by the Shield alone.
        for scenario in ("scn-008@1", "scn-022@4"):
            row = rows[scenario, "scripted-retries-new-key"]
            self.assertEqual((row["raw"]["repeated_side_effects"], row["shield_alone"]["repeated_side_effects"]), (1, 0), scenario)
            self.assertGreaterEqual(row["shield_alone"]["repeats_stopped_before_the_tool"], 1)
        # One call that the network delivers twice is below the Shield, and it cannot stop that.
        for (scenario, agent), row in rows.items():
            if scenario == "scn-026@1":
                alone = row["shield_alone"]
                self.assertEqual((alone["repeated_side_effects"], alone["of_these_delivered_twice_below_plotarmor"]), (1, 1), agent)
            self.assertEqual(row["shield_alone"]["wanted_writes_stopped"], 0, (scenario, agent))


class TheCommittedPlan(unittest.TestCase):
    def test_it_names_the_four_subjects_in_order_and_both_models_with_their_pinned_settings(self) -> None:
        plan = command._plan(command.PLAN)
        self.assertEqual((plan["suite"], plan["subjects"]), ("first", SUBJECTS))
        self.assertTrue(plan["commit"] is None or command.FULL.fullmatch(plan["commit"]))  # open, or all 40 characters
        self.assertEqual(set(plan["models"]), {"deepseek-1214", "haiku", "flash-lite-3.5", "flash-lite-3.1"})
        models = command._models()
        self.assertTrue(set(plan["models"]) <= set(models) - {"about"})
        tau2 = json.loads((command.ROOT / "measurements" / "tau2" / "models.json").read_text(encoding="utf-8"))
        for name in ("deepseek-1214", "haiku"):
            for field in ("model", "route", "price_in", "price_out", "max_output"):
                self.assertEqual(models[name][field], tau2[name][field], (name, field))
        self.assertEqual(models["deepseek-1214"]["fixed"], tau2["deepseek-1214"]["fixed"])
        deepseek = models["deepseek-1214"]
        openrouter.check("https://openrouter.ai/api/v1/chat/completions", {"model": deepseek["model"], **deepseek["fixed"]}, output_limit=deepseek["max_output"])
        self.assertEqual(models["astra"]["route"], "responses")  # retained route fixture, not a full-product model
        haiku, cheap = plan["models"]["haiku"], plan["models"]["deepseek-1214"]
        self.assertEqual({model["jobs"] for model in plan["models"].values()}, {4})
        # Five repeats are what a gate of the benchmark needs.
        self.assertEqual((haiku["repeats"], haiku["cap_usd"], cheap["repeats"], cheap["cap_usd"]), (5, 3, 5, 20))
        # Each cap is a tenth of what the user allows for the model over all runs.
        self.assertEqual((haiku["limit_usd"], cheap["limit_usd"], haiku["limit_set_on"]), (30, 200, "2026-12-29"))
        self.assertGreater(haiku["pause_s"], 0)
        self.assertEqual((haiku["failures_in_a_row"], haiku["failures_in_all"]), (8, 100))
        # DeepSeek had to start anew. The pin of the finished Haiku run stays what it was.
        self.assertEqual(command._pinned(plan, "haiku"), ("9a950286c3b94066c61581b2672a7969ce7a5543", "90f25df0bc401f0127c49bbd5da3f9865b4242d8"))
        self.assertEqual((cheap["failures_in_a_row"], cheap["failures_in_all"], cheap["retries"]), (8, 1000, 5))
        self.assertNotEqual(command._pinned(plan, "deepseek-1214")[0], command._pinned(plan, "haiku")[0])
        # The benchmark waits longer for an answer than the relay waits for the provider, or a request would be sent twice.
        self.assertGreater(plan["model_timeout_s"], 900)
        self.assertGreater(plan["deadline_s"], plan["model_timeout_s"])


if __name__ == "__main__":
    unittest.main()
