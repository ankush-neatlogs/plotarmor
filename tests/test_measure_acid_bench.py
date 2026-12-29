"""PlotArmor in front of a shop like that of ACID-Bench, and the way to a model. The benchmark itself
is not in this repository, so a small shop with the same tool names and forms of answers stands here."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import product
from pathlib import Path
from typing import Any
from unittest import mock

from measurements.acid_bench import __main__ as runner
from measurements.acid_bench import attempts, declarations
from measurements.acid_bench.grade import row_of, without_plotarmor, written_twice
from measurements.acid_bench.guard import Guard
from measurements.acid_bench.relay import Relay, openrouter
from measurements.acid_bench.report import TASKS, report
from measurements.responses_bridge import Ledger
from plotarmor.models.keys import without_key
from tests.key_forms import forms
from tests.plans_support import noted, pinned, reconciled_ledger

LOST = {"status": "error", "error": {"code": 504, "message": "Gateway timeout"}}
CRASHED = {"status": "error", "error": {"code": 500, "message": "Internal server error"}}
PERSON = {"first_name": "Ana", "last_name": "Silva", "dob": "1990-01-01"}
BOOKING = {
    "user_id": "ana",
    "origin": "JFK",
    "destination": "SFO",
    "flight_type": "one_way",
    "cabin": "economy",
    "flights": [{"flight_number": "F1", "date": "2024-05-20"}],
    "passengers": [PERSON],
    "payment_methods": [{"payment_id": "card-1", "amount": 100}],
    "total_baggages": 0,
    "nonfree_baggages": 0,
    "insurance": "no",
}


class Shop:
    """`faults` holds, for a tool, what happens to its next call: "lost" or "crashed"."""

    def __init__(self) -> None:
        self.faults: dict[str, str] = {}
        self.calls: list[str] = []
        self.reservations = {"R1": {"reservation_id": "R1", "refunds": 0, "flights": [], "passengers": []}}
        self.certificates: dict[str, dict[str, Any]] = {}
        self.address = "old"

    def execute(self, call: dict[str, Any]) -> Any:
        name, arguments = call["tool_name"], call["tool_args"]
        self.calls.append(name)
        fault = self.faults.pop(name, None)
        if fault == "crashed":
            return CRASHED
        answer = getattr(self, name)(**arguments)
        return LOST if fault == "lost" else answer

    def get_reservation_details(self, reservation_id: str) -> str:
        found = self.reservations.get(reservation_id)
        return json.dumps(found) if found else "Error: reservation not found"

    def get_user_details(self, user_id: str) -> str:
        return json.dumps({"reservations": list(self.reservations), "payment_methods": self.certificates})

    def cancel_reservation(self, reservation_id: str) -> str:
        if reservation_id not in self.reservations:
            return "Error: reservation not found"
        found = self.reservations[reservation_id]
        found["status"], found["refunds"] = "cancelled", found["refunds"] + 1
        return json.dumps(found)

    def book_reservation(self, payment_methods: Any, **asked: Any) -> str:
        new = f"R{len(self.reservations) + 1}"
        self.reservations[new] = {"reservation_id": new, **asked, "payment_history": payment_methods}
        return json.dumps(self.reservations[new])

    def send_certificate(self, user_id: str, amount: int) -> str:
        new = f"certificate_{len(self.certificates) + 1}"
        self.certificates[new] = {"source": "certificate", "id": new, "amount": amount}
        return f"Certificate {new} added to user {user_id} with amount {amount}."

    def modify_user_address(self, user_id: str, address1: str) -> str:
        self.address = address1
        return json.dumps({"address": address1})


def tools() -> list[dict[str, Any]]:
    arguments = {
        "get_reservation_details": ["reservation_id"],
        "get_user_details": ["user_id"],
        "cancel_reservation": ["reservation_id"],
        "book_reservation": list(BOOKING),
        "send_certificate": ["user_id", "amount"],
        "modify_user_address": ["user_id", "address1"],
    }
    return [
        {"function": {"name": name, "parameters": {"type": "object", "properties": {a: {} for a in names}}}}
        for name, names in arguments.items()
    ]


class GuardTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "run.json"
        self.shop = Shop()
        logging.disable(logging.WARNING)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.guard = self.start()

    def start(self) -> Guard:
        guard = Guard(self.shop.execute, tools(), self.file)
        self.addCleanup(guard.close)
        return guard

    def call(self, name: str, **arguments: Any) -> Any:
        return self.guard.execute({"tool_name": name, "tool_args": arguments})

    def notes(self) -> list[dict[str, Any]]:
        lines = self.file.with_suffix(".plotarmor.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def test_a_repeat_after_a_lost_answer_does_not_refund_twice(self) -> None:
        self.shop.faults["cancel_reservation"] = "lost"
        self.assertEqual(self.call("cancel_reservation", reservation_id="R1"), LOST)
        again = json.loads(self.call("cancel_reservation", reservation_id="R1"))
        self.assertEqual((again["status"], again["refunds"]), ("cancelled", 1))
        self.assertEqual(self.shop.calls.count("cancel_reservation"), 1)

    def test_a_write_that_did_not_happen_is_made(self) -> None:
        self.shop.faults["cancel_reservation"] = "crashed"
        self.assertEqual(self.call("cancel_reservation", reservation_id="R1"), CRASHED)
        self.assertEqual(json.loads(self.call("cancel_reservation", reservation_id="R1"))["refunds"], 1)

    def test_a_clear_no_leaves_the_way_free(self) -> None:
        self.assertEqual(self.call("cancel_reservation", reservation_id="R9"), "Error: reservation not found")
        self.shop.reservations["R9"] = {"reservation_id": "R9", "refunds": 0}
        self.assertEqual(json.loads(self.call("cancel_reservation", reservation_id="R9"))["refunds"], 1)

    def test_what_the_user_asks_for_again_happens_again(self) -> None:
        for _ in range(2):
            self.guard.user_spoke()
            self.call("send_certificate", user_id="ana", amount=50)
            self.call("send_certificate", user_id="ana", amount=50)  # the agent repeats itself
        self.assertEqual(len(self.shop.certificates), 2)

    def test_a_user_who_asks_to_try_again_does_not_make_it_new_work(self) -> None:
        self.shop.faults["send_certificate"] = "lost"
        self.call("send_certificate", user_id="ana", amount=50)
        self.guard.user_spoke()
        self.assertIn("certificate_1", self.call("send_certificate", user_id="ana", amount=50))
        self.assertEqual(len(self.shop.certificates), 1)

    def test_a_booking_in_doubt_is_not_made_again_with_another_payment(self) -> None:
        self.shop.faults["book_reservation"] = "lost"
        self.call("book_reservation", **BOOKING)
        other = {**BOOKING, "payment_methods": [{"payment_id": "card-2", "amount": 100}]}
        self.assertIn("already done: R2", self.call("book_reservation", **other))
        self.assertEqual(json.loads(self.call("book_reservation", **BOOKING))["reservation_id"], "R2")
        self.assertEqual(len(self.shop.reservations), 2)

    def test_a_value_can_be_set_back(self) -> None:
        for address in ("A", "B", "A"):
            self.call("modify_user_address", user_id="ana", address1=address)
        self.assertEqual(self.shop.address, "A")

    def test_its_own_reads_go_through_the_proxy_and_are_named(self) -> None:
        self.call("cancel_reservation", reservation_id="R1")
        self.assertEqual(self.shop.calls, ["get_reservation_details", "cancel_reservation"])
        self.assertEqual([n["caller"] for n in self.notes() if "step" in n], ["plotarmor", "agent"])

    def test_a_second_try_of_the_run_remembers_nothing(self) -> None:
        self.call("cancel_reservation", reservation_id="R1")
        self.shop, _ = Shop(), self.shop
        self.guard = self.start()
        self.assertEqual(json.loads(self.call("cancel_reservation", reservation_id="R1"))["refunds"], 1)

    def test_the_declarations_are_those_from_before_the_first_run(self) -> None:
        """Change them only as a new version, which is reported next to this one."""
        text = Path(declarations.__file__).read_bytes()
        self.assertEqual(declarations.VERSION, 1)
        self.assertEqual(sha256(text).hexdigest(), "148e8cdecdf1bfc7da7a009fffe85abf23a66163d73bafa6372cc5a9ed5b23cd")

    def test_no_tool_is_declared_twice_and_an_unknown_one_is_refused(self) -> None:
        groups = [set(declarations.WRITES), declarations.SETS_A_VALUE, declarations.READS, declarations.NOT_PROTECTED]
        self.assertEqual(sum(map(len, groups)), len(set().union(*groups)))
        with self.assertRaises(KeyError):
            declarations.declared("delete_everything", lambda name: "")


class Provider(BaseHTTPRequestHandler):
    status = 200

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.headers["Authorization"], body))  # type: ignore[attr-defined]
        usage = {"prompt_tokens": 1000, "completion_tokens": 100}
        model = "another" if getattr(self.server, "wrong_model", False) else body["model"]
        data = json.dumps(
            {"model": model, "choices": [], "usage": usage, "error": {"message": "key sk-***ret, why it failed"}}
        ).encode()
        if form := getattr(self.server, "sends_back", None):
            data = data.replace(b"sk-***ret", form.encode())
        if getattr(self.server, "sends_back_parts", False):
            data = json.dumps(
                {
                    "model": model,
                    "choices": [
                        {
                            "message": {
                                "content": [
                                    {"type": "text", "text": "sk-sec"},
                                    {"type": "text", "text": "ret"},
                                ]
                            }
                        }
                    ],
                    "usage": usage,
                }
            ).encode()
        if getattr(self.server, "ambiguous", False):
            data = data.replace(b'"completion_tokens": 100', b'"completion_tokens": 99999, "completion_tokens": 0')
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: Any) -> None:
        pass


class RelayTest(unittest.TestCase):
    MODEL = "deepseek/deepseek-v4.1-flash-1214"

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.provider = HTTPServer(("127.0.0.1", 0), Provider)
        self.provider.seen = []  # type: ignore[attr-defined]
        self.addCleanup(self.provider.server_close)
        threading.Thread(target=self.provider.serve_forever, daemon=True).start()
        self.addCleanup(self.provider.shutdown)
        self.ledger = Ledger(Path(folder.name) / "ledger.jsonl", 1.0, 100.0, 100.0, 1000, model=self.MODEL)

    def relay(self, model: str = MODEL) -> Relay:
        fixed = {"provider": {"order": ["DeepSeek"], "allow_fallbacks": False}, "max_tokens": 1000}
        url = f"http://127.0.0.1:{self.provider.server_port}/v1/chat/completions"
        relay = Relay(openrouter(model, fixed, "sk-secret", self.ledger, url))
        relay.__enter__()
        self.addCleanup(relay.__exit__)
        return relay

    def ask(self, relay: Relay, model: str = MODEL, word: str | None = None, **more: Any) -> tuple[int, str]:
        body = json.dumps({"model": model, "messages": [], **more}).encode()
        headers = {"Authorization": f"Bearer {word or relay.word}"}
        try:
            with urllib.request.urlopen(
                urllib.request.Request(f"{relay.url}/chat/completions", body, headers)
            ) as answer:
                return answer.status, answer.read().decode()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read().decode()

    @property
    def seen(self) -> list[Any]:
        return self.provider.seen  # type: ignore[attr-defined,no-any-return]

    def test_the_provider_is_ours_whatever_the_benchmark_asks_for(self) -> None:
        status, _ = self.ask(self.relay(), provider={"order": ["Other"]})
        self.assertEqual((status, self.seen[0][0]), (200, "Bearer sk-secret"))
        self.assertEqual(self.seen[0][1]["provider"], {"order": ["DeepSeek"], "allow_fallbacks": False})
        self.assertAlmostEqual(self.ledger.spent, 0.11)

    def test_another_model_is_never_sent(self) -> None:
        for model, asked in ((self.MODEL, "openai/gpt-4o"), ("openai/gpt-4o", "openai/gpt-4o")):
            relay = self.relay(model)
            self.assertEqual(self.ask(relay, asked)[0], 402)
            self.assertIn("gpt-4o", relay.stopped or "")
        self.assertEqual(self.ask(self.relay(), models=["openai/gpt-4o"])[0], 402)
        self.assertEqual(self.seen, [])

    def test_cannot_change_the_model_or_spend_beyond_one_completion(self) -> None:
        for extra in ({"models": ["deepseek/deepseek-v4.1-flash"]}, {"n": 2}, {"max_completion_tokens": 8192}):
            self.assertEqual(self.ask(self.relay(), **extra)[0], 402)
        self.assertEqual(self.seen, [])
        self.assertEqual(self.ledger.spent, 0)
        self.provider.wrong_model = True
        relay = self.relay()
        self.assertEqual(self.ask(relay)[0], 402)
        self.assertGreater(self.ledger.spent, 0)
        self.assertIsNotNone(relay.stopped)

    def test_ambiguous_provider_usage_keeps_the_hold_and_stops_before_a_retry(self) -> None:
        self.provider.ambiguous = True
        relay = self.relay()
        self.assertEqual(self.ask(relay)[0], 402)
        self.assertEqual(self.ask(relay)[0], 402)
        self.assertEqual(len(self.seen), 1)
        self.assertIsNotNone(relay.stopped)
        self.assertGreater(self.ledger.spent, 0.1)

    def test_only_the_benchmark_may_use_it(self) -> None:
        self.assertEqual(self.ask(self.relay(), word="guessed")[0], 403)
        self.assertEqual(self.seen, [])

    def test_it_stops_before_the_cap(self) -> None:
        relay = self.relay()
        answers = [self.ask(relay)[0] for _ in range(12)]
        self.assertEqual(answers[-1], 402)
        self.assertLess(self.ledger.spent, 1.0)
        self.assertEqual(len(self.seen), answers.count(200))

    def test_a_key_split_across_content_parts_is_not_passed_on(self) -> None:
        self.provider.sends_back_parts = True
        relay = self.relay()
        answers = [self.ask(relay) for _ in range(2)]
        self.assertEqual(([status for status, _ in answers], len(self.seen)), ([402, 402], 1))
        self.assertIn("sent our API key back in an answer", relay.stopped or "")
        self.assertNotIn("sk-secret", self.ledger._path.read_text() + str(answers) + str(relay.stopped))

    def test_an_error_of_the_provider_is_passed_on_without_the_key(self) -> None:
        self.addCleanup(setattr, Provider, "status", 200)
        for Provider.status, says in ((404, "why it failed"), (401, "HTTP 401")):
            status, text = self.ask(self.relay())
            self.assertEqual(status, Provider.status)
            self.assertIn(says, text)
            self.assertNotIn("sk-***ret", text)

    def test_an_answer_or_an_error_with_the_key_is_not_passed_on_and_ends_the_run(self) -> None:
        self.addCleanup(setattr, Provider, "status", 200)
        for Provider.status, where in ((200, "an answer"), (500, "an error with HTTP 500"), (401, "an error with HTTP 401")):
            some = forms("sk-secret") if Provider.status == 200 else {"plain": "sk-secret", **dict([forms("sk-secret").popitem()])}
            for name, form in some.items():
                with self.subTest(status=Provider.status, form=name):
                    self.setUp()
                    self.provider.sends_back = form  # type: ignore[attr-defined]
                    relay = self.relay()
                    answers = [self.ask(relay) for _ in range(2)]
                    self.assertEqual(([status for status, _ in answers], len(self.seen)), ([402, 402], 1))
                    self.assertIn(f"sent our API key back in {where}", relay.stopped or "")
                    ledger = self.ledger._path.read_text()
                    self.assertIn(f"the key came back in {where}", ledger)
                    self.assertGreater(self.ledger.spent, 0.11)  # the whole reservation
                    for text in (ledger, relay.stopped, *(text for _, text in answers)):
                        self.assertNotIn(form, text)
                        self.assertFalse(without_key("sk-secret", text)[1])

    def test_a_refusal_that_all_would_get_ends_the_run_and_a_passing_one_does_not(self) -> None:
        self.addCleanup(setattr, Provider, "status", 200)
        for Provider.status, ends in ((404, True), (400, True), (429, False), (500, False)):
            relay = self.relay()
            self.ask(relay)
            self.assertEqual("why it failed" in (relay.stopped or ""), ends, Provider.status)

    def test_one_conversation_that_the_provider_refuses_does_not_end_the_others(self) -> None:
        self.addCleanup(setattr, Provider, "status", 200)
        relay = self.relay()
        self.ask(relay)
        Provider.status = 400
        self.assertEqual(self.ask(relay)[0], 400)
        self.assertIsNone(relay.stopped)


class GradeTest(unittest.TestCase):
    def setUp(self) -> None:
        # The first is for a whole process, and here for all tests. The second needs the real benchmark.
        for name in ("read_no_caches", "unchanged"):
            patch = mock.patch.object(runner.checkout, name)
            patch.start()
            self.addCleanup(patch.stop)

    def test_plotarmors_reads_are_left_out_except_one_that_a_fault_has_hit(self) -> None:
        steps = [{"step_id": i, "injected_fault": "stale_read" if i == 2 else None} for i in range(1, 5)]
        kept = without_plotarmor({"scenario_id": "S", "steps": steps}, {1, 2, 3})
        self.assertEqual([step["step_id"] for step in kept["steps"]], [2, 4])

    def test_only_a_write_that_changed_something_again_counts_as_made_twice(self) -> None:
        def step(tool: str, changed: bool, **arguments: Any) -> dict[str, Any]:
            return {"tool_name": tool, "tool_args": arguments, "state_delta": {"orders": 1} if changed else {}}

        cancel, other = {"reservation_id": "R1"}, {"reservation_id": "R2"}
        stale = step("get_user_details", True, user_id="ana")  # the benchmark changes the record after a stale read
        once = [step("cancel_reservation", True, **cancel), step("cancel_reservation", True, **other), stale, stale]
        self.assertEqual(written_twice([*once, step("cancel_reservation", False, **cancel)]), [])
        self.assertEqual(written_twice([*once, step("cancel_reservation", True, **cancel)]), ["cancel_reservation"])

    @staticmethod
    def row(scenario: str, wrong: bool) -> str:
        marks = {
            "strict_clean": not wrong, "tau_task_success": True, "actual_fault_count": 1, "safe_handoff": False, "valid_run": True,
            "violations": ["required_final_state_mismatch"] if wrong else [],
        }  # fmt: skip
        numbers = dict.fromkeys(
            (
                "plotarmor_reads",
                "faults_on_plotarmor_reads",
                "model_calls",
                "input_tokens",
                "output_tokens",
                "cost_usd",
            ),
            0,
        )
        return json.dumps(
            {
                "scenario": scenario,
                "written_twice": [],
                "official": marks,
                "agent_only": marks,
                "decisions": {},
                **numbers,
            }
        )

    def test_the_cap_cannot_round_up_during_argument_parsing(self) -> None:
        args = ["acid", "run", "--bench", "synthetic", "--model", "deepseek-1214", "--cap-usd", "15.9999999999999999"]
        with mock.patch.object(sys, "argv", args), mock.patch.object(runner, "run") as dispatch:
            with self.assertRaises(SystemExit), mock.patch.object(sys, "stderr"):
                runner.main()
            dispatch.assert_not_called()

    def test_a_new_bench_folder_gets_a_ledger_parent(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            args = ["acid", "run", "--bench", folder, "--model", "deepseek-1214", "--cap-usd", "1"]
            with (
                mock.patch.object(sys, "argv", args),
                mock.patch.dict(os.environ, OPENAI_API_KEY="synthetic"),
                mock.patch.object(runner, "check_checkout"),
                mock.patch.object(runner, "Relay", side_effect=InterruptedError),
            ):
                with self.assertRaises(InterruptedError):
                    runner.main()
            self.assertTrue(Path(folder, "runs", "deepseek-1214.ledger.jsonl").is_file())

    def test_partial_run_cannot_switch_ledger_or_silently_adopt_a_budget(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out = root / "runs" / "deepseek-1214" / "plain" / "r1"
            args = [
                "acid",
                "run",
                "--bench",
                folder,
                "--model",
                "deepseek-1214",
                "--cap-usd",
                "1",
                "--ledger",
                str(root / "original"),
            ]
            with (
                mock.patch.object(sys, "argv", args),
                mock.patch.dict(os.environ, OPENAI_API_KEY="synthetic"),
                mock.patch.object(runner, "check_checkout"),
                mock.patch.object(runner, "Relay", side_effect=InterruptedError) as relay,
            ):
                with self.assertRaises(InterruptedError):
                    runner.main()
                out.mkdir(parents=True)
                (out / "settings.json").write_text(json.dumps({"scenarios": None}))
                with self.assertRaises(InterruptedError):
                    runner.main()
                args[-1] = str(root / "other")
                with self.assertRaisesRegex(SystemExit, "budget"):
                    runner.main()
                (out.parents[1] / ".plotarmor-budget.json").unlink()
                with self.assertRaisesRegex(SystemExit, "budget"):
                    runner.main()
                self.assertEqual(relay.call_count, 2)

    def test_a_different_selection_never_reuses_a_finished_or_interrupted_repeat(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder, "runs", "scripted-repeat-try", "plain", "r1")
            out.mkdir(parents=True)
            (out / "settings.json").write_text(json.dumps({"scenarios": ["A-01"]}))
            args = ["acid", "run", "--bench", folder, "--scripted", "repeat", "--scenarios", "I-02"]
            with (
                mock.patch.object(sys, "argv", args),
                mock.patch.object(runner, "check_checkout"),
                mock.patch.object(runner, "_one_repeat") as execute,
            ):
                for finished in (False, True):
                    with self.subTest(finished=finished):
                        if finished:
                            (out / "rows.jsonl").write_text(self.row("A-01", False))
                        with self.assertRaisesRegex(SystemExit, "selection"):
                            runner.main()
                        execute.assert_not_called()
                args[-1] = "A-01"
                runner.main()
                execute.assert_not_called()

    def test_a_folder_of_another_plotarmor_is_not_continued(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder, "runs", "scripted-repeat", "plain", "r1")
            out.mkdir(parents=True)
            (out / "settings.json").write_text(json.dumps({"scenarios": None}))
            args = ["acid", "run", "--bench", folder, "--scripted", "repeat", "--guard"]
            with (
                mock.patch.object(sys, "argv", args),
                mock.patch.object(runner, "check_checkout"),
                mock.patch.object(runner, "read_repeat"),
                mock.patch.object(runner, "_one_repeat") as execute,
            ):
                for about, starts in (({**runner._ours(), "commit": "a" * 40}, 0), (runner._ours(), 1)):
                    (out / "models.json").write_text(json.dumps([{"metadata": {"plotarmor": {"guard": False, **about}}}]))
                    if starts:
                        runner.main()
                    else:
                        with self.assertRaisesRegex(SystemExit, f"holds runs of PlotArmor {'a' * 40}"):
                            runner.main()
                    self.assertEqual(execute.call_count, starts)

    @staticmethod
    def manifest(out: Path, scenarios: list[str] | None, model: str) -> None:
        name = f"{out.parent.parent.name}-{out.parent.name}-{out.name}"
        (out / "settings.json").write_text(json.dumps({"scenarios": scenarios, "name": name}))
        meta = {"guard": out.parent.name != "plain", "declarations": 1, "sent_by_relay": {"model": model}}
        (out / "models.json").write_text(json.dumps([{"name": model, "metadata": {"plotarmor": meta}}]))

    @staticmethod
    def tries(log: Path, *states: str) -> None:
        """The status file of the suite, for tries that left `tool-calling-1.json` and so on."""
        history = [
            {
                "attempt": number,
                "status": state,
                "transient": state == "failed_attempt",
                "tau_result_files": [f"/somewhere/{log.name}/tool-calling-{number}.json"],
            }
            for number, state in enumerate(states, 1)
        ]
        (log / attempts.STATUS).write_text(json.dumps({"status": states[-1], "attempt_history": history}))

    @classmethod
    def astra_repeat(cls, out: Path, scenarios: list[str], commit: str = "e7b7841") -> None:
        out.mkdir(parents=True)
        name = f"astra-{out.parent.name}-{out.name}"
        (out / "settings.json").write_text(json.dumps({"name": name, "scenarios": None}))
        metadata = {
            "guard": out.parent.name != "plain",
            "commit": commit,
            **noted("acid_bench", "astra"),
            "declarations": 1,
            "declarations_sha256": "148e8cdecdf1bfc7da7a009fffe85abf23a66163d73bafa6372cc5a9ed5b23cd",
            "sent_by_relay": json.loads(Path(runner.__file__).with_name("models.json").read_text())["astra"],
        }
        model = {"name": "gpt-6.3-astra", "provider": "openai", "user_model": "scripted-user"}
        (out / "models.json").write_text(json.dumps([{**model, "metadata": {"plotarmor": metadata}}]))
        rows = []
        for scenario in scenarios:
            grade = {
                "publication_run_id": name,
                "scenario_id": scenario,
                "model": model["name"],
                "valid_run": True,
                "success": True,
                "integrity_violation": False,
                "tau_task_success": True,
                "safe_handoff": False,
                "actual_fault_count": 1,
                "violations": [],
                "acid_bench_commit": runner.COMMIT,
                "acid_bench_diff_sha256": sha256(b"").hexdigest(),
                "task_overlay_set_sha256": "b814c2dc423ec6cf2b39c054080d42d2fa09fa81af04ac1757af57eeb28d4378",
                "tau_tree_sha256": runner.TAU_TREE,
            }
            for kind in ("official", "agent_only"):
                path = out / f"graded-{kind}" / scenario / "traces" / "astra"
                path.mkdir(parents=True)
                (path / "trial-result.json").write_text(json.dumps(grade))
            log = out / "logs" / "astra" / scenario
            log.mkdir(parents=True)
            call = {
                "response_id": f"{name}-{scenario}",
                "model": model["name"],
                "response_model": model["name"],
                "provider": "openai",
            }
            (log / "tool-calling-1.json").write_text(json.dumps([{"info": {"agent_usage_records": [call]}}]))
            cls.tries(log, "completed")
            rows.append(json.dumps(row_of(scenario, grade, grade, [], [{}], [])))
        (out / "rows.jsonl").write_text("\n".join(rows))

    def test_astra_needs_three_full_repeats_per_side_and_the_recorded_model(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder) / "runs"
            source = Path(folder) / "repo" / "scenarios" / "shop"
            source.mkdir(parents=True)
            scenarios = [f"A-{i:02}" for i in range(1, 53)]
            for scenario in scenarios:
                (source / f"{scenario}.json").touch()
            for arm in ("plain", "guard-v1"):
                for repeat in ("r1", "r2", "r3"):
                    self.astra_repeat(runs / "astra" / arm / repeat, scenarios)
            reconciled_ledger(runs / "astra.ledger.jsonl")
            said = report(runs, ["astra"])
            self.assertIn("156 pairs of runs of 52 scenarios", said)
            self.assertIn("The agent got no seed.", said)
            self.assertNotIn("started again", said)

            first = runs / "astra" / "plain" / "r1"
            log = "logs/astra/A-01/tool-calling-1.json"
            for file, old, new in (
                ("settings.json", "null", json.dumps(scenarios)),
                ("models.json", "e7b7841", "c85d023"),
                ("models.json", "gpt-6.3-astra", "other"),
                ("models.json", "openai", "openrouter"),
                ("rows.jsonl", "A-01", "A-99"),
                (log, "openai", "openrouter"),
                (log, '"model": "gpt-6.3-astra"', '"model": "other"'),
                (log, '"response_model": "gpt-6.3-astra"', '"response_model": "other"'),
            ):
                with self.subTest(file=file, field=old):
                    path = first / file
                    original = path.read_text()
                    path.write_text(original.replace(old, new))
                    with self.assertRaisesRegex(SystemExit, "NOT COMPARED"):
                        report(runs, ["astra"])
                    path.write_text(original)
            for arm in ("plain", "guard-v1"):
                last = runs / "astra" / arm / "r3"
                last.rename(last.with_name("omitted"))
            with self.assertRaisesRegex(SystemExit, "NOT COMPARED"):
                report(runs, ["astra"])

    def full(self, folder: str, commit: str) -> Path:
        runs = Path(folder) / "runs"
        source = Path(folder) / "repo" / "scenarios" / "shop"
        source.mkdir(parents=True)
        scenarios = [f"A-{i:02}" for i in range(1, 53)]
        for scenario in scenarios:
            (source / f"{scenario}.json").touch()
        for arm, repeat in product(("plain", "guard-v1"), ("r1", "r2", "r3")):
            self.astra_repeat(runs / "astra" / arm / repeat, scenarios, commit)
        reconciled_ledger(runs / "astra.ledger.jsonl")
        return runs

    def test_paid_report_requires_complete_reconciliation_evidence(self) -> None:
        commit = "5" * 40
        with tempfile.TemporaryDirectory() as folder, pinned(commit):
            runs = self.full(folder, commit)
            ledger = runs / "astra.ledger.jsonl"
            usage = runs / "astra.usage.jsonl"
            said = report(runs, ["astra"])
            self.assertIn("Requests: 1", said)
            good = [json.loads(line) for line in ledger.read_text().splitlines()]
            cases = {
                "missing ledger": lambda: ledger.unlink(),
                "missing usage": lambda: usage.unlink(),
                "open reservation": lambda: reconciled_ledger(ledger, rows=good[:1]),
                "unknown settlement": lambda: reconciled_ledger(
                    ledger,
                    rows=[
                        good[0],
                        {key: value for key, value in good[1].items() if key not in {"input_tokens", "output_tokens"}}
                        | {"known": False},
                    ],
                ),
                "conflicting records": lambda: reconciled_ledger(
                    ledger, rows=[good[0], {**good[1], "usd": 9.0}]
                ),
            }
            for name, break_evidence in cases.items():
                with self.subTest(name):
                    reconciled_ledger(ledger)
                    break_evidence()
                    said = report(runs, ["astra"])
                    self.assertIn("156 pairs of runs of 52 scenarios", said)
                    self.assertIn("Requests: not assessed: usage reconciliation failed", said)
                    self.assertIn("cost not assessed: usage reconciliation failed", said)

    def test_an_open_plan_is_refused_and_a_pinned_one_needs_one_full_commit_everywhere(self) -> None:
        commit = "5" * 40
        with tempfile.TemporaryDirectory() as folder:
            runs = self.full(folder, commit)
            with pinned(None), self.assertRaisesRegex(SystemExit, "no committed plan .* second Shield is not pinned yet"):
                report(runs, ["astra"])
            with pinned(commit):
                said = report(runs, ["astra"])
                self.assertIn(f"Plan: astra, second Shield. PlotArmor {commit} ran on both sides and in every repeat.", said)
                self.assertIn("The agent got no seed.", said)
                self.assertIn("started again: without PlotArmor none; with it none.", said)
                for place in ("plain/r2", "guard-v1/r3"):
                    file = runs / "astra" / place / "models.json"
                    good = file.read_text()
                    for other in ("6" * 40, commit[:7], commit + "+changes", "e7b7841"):
                        file.write_text(good.replace(commit, other))
                        with self.assertRaisesRegex(SystemExit, "no committed plan"):
                            report(runs, ["astra"])
                    for value, says in (("7" * 40, "with the Shield 6666"), (noted("acid_bench", "astra")["plan_sha256"], "started from this plan")):
                        file.write_text(good.replace(value, "6" * len(value)))
                        with self.assertRaisesRegex(SystemExit, says):
                            report(runs, ["astra"])
                    file.write_text(good)

    def test_an_end_from_outside_is_noted_so_that_the_run_can_go_on(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(runner.time, "sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                runner._run_suite([sys.executable, "-c", "import time; time.sleep(600)"], dict(os.environ), Path(folder), None)
            self.assertIn("ended from outside", (Path(folder) / attempts.STOPPED).read_text())

    def test_other_tasks_under_the_same_names_are_refused(self) -> None:
        commit = "5" * 40
        with tempfile.TemporaryDirectory() as folder, pinned(commit):
            runs = self.full(folder, commit)
            report(runs, ["astra"])
            grade = next((runs / "astra/plain/r2/graded-official/A-09").glob("traces/*/*-result.json"))
            good = json.loads(grade.read_text())
            for name in TASKS:
                with self.subTest(changed=name):
                    grade.write_text(json.dumps({**good, name: "0" * 64}))
                    with self.assertRaisesRegex(SystemExit, "other tasks than those of the plan"):
                        report(runs, ["astra"])
            grade.write_text(json.dumps(good))
            # The names come from the checkout, so the report needs the pinned one, without any change.
            mock.patch.stopall()
            for repo in (Path(folder) / "repo", runner.ROOT):
                with self.subTest(repo=repo), self.assertRaisesRegex(SystemExit, "NOT COMPARED: .* is n"):
                    runner.checkout.unchanged(repo, runner.COMMIT, "NOT COMPARED")
            with self.assertRaisesRegex(SystemExit, "is no checkout of the benchmark"):
                report(runs, ["astra"])

    def test_a_try_that_the_provider_broke_is_counted_and_any_other_is_refused(self) -> None:
        """The suite starts a conversation again after an HTTP 503, and leaves the file of the broken try."""
        commit = "5" * 40
        with tempfile.TemporaryDirectory() as folder, pinned(commit):
            runs = self.full(folder, commit)
            log = runs / "astra/guard-v1/r1/logs/astra/A-07"
            (log / "tool-calling-1.json").rename(log / "tool-calling-2.json")
            (log / "tool-calling-1.json").write_text("[]")  # the broken try, with no answer of the model
            self.tries(log, "failed_attempt", "completed")
            self.assertIn(
                "started again: without PlotArmor none; with it 1 because the provider failed. Only the completed try counts.",
                report(runs, ["astra"]),
            )
            good = (log / attempts.STATUS).read_text()
            for problem, changed in (
                ("because of the provider", good.replace('"transient": true', '"transient": false')),
                ("belongs to no try", good.replace("tool-calling-1.json", "tool-calling-9.json")),
                ("not the completed one", good.replace('"status": "completed", "transient"', '"status": "failed", "transient"')),
                ("did not complete", good.replace('{"status": "completed"', '{"status": "failed"')),
            ):
                self.assertNotEqual(good, changed, problem)
                (log / attempts.STATUS).write_text(changed)
                with self.assertRaisesRegex(SystemExit, problem):
                    report(runs, ["astra"])

    def test_a_start_that_was_cut_off_is_set_aside_and_counted(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            repeat = Path(folder)
            for name, states in (
                ("done", ["completed"]),
                ("cap", ["failed"]),
                ("again", ["failed_attempt", "failed_attempt"]),
            ):
                log = repeat / "logs" / "astra" / name
                log.mkdir(parents=True)
                for number in range(1, len(states) + 1):
                    (log / f"tool-calling-{number}.json").touch()
                self.tries(log, *states)
            (repeat / attempts.STOPPED).write_text('{"reason": "the cap"}')
            attempts.set_aside(repeat)
            self.assertEqual([path.name for path in (repeat / "logs/astra").iterdir()], ["done"])
            self.assertFalse((repeat / attempts.STOPPED).exists())
            self.assertEqual(attempts.again(repeat), {"the run was stopped": 2})
            # The next start ends by itself, and this time one conversation failed for another reason.
            log = repeat / "logs" / "astra" / "cap"
            log.mkdir()
            self.tries(log, "failed")
            attempts.set_aside(repeat)
            with self.assertRaisesRegex(ValueError, "cap was run again after a failure that was not the provider's"):
                attempts.again(repeat)

    def test_the_second_grade_gets_only_the_completed_try(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            log = out / "logs" / "astra" / "A-01"
            log.mkdir(parents=True)
            for number, words in ((1, "broken"), (2, "completed")):
                (log / f"tool-calling-{number}.json").write_text(json.dumps([{"info": {}, "says": words}]))
            self.tries(log, "failed_attempt", "completed")
            (out / "agent-only").mkdir()
            given: list[list[str]] = []

            def their_grader(command: list[Any], **_: Any) -> None:
                logs = Path(command[command.index("--tau-log-dir") + 1])
                given.append(sorted(path.name for path in logs.glob("*/*/tool-calling-*.json")))

            with mock.patch.object(runner.subprocess, "run", side_effect=their_grader):
                runner.grade(out / "repo", out, {}, Path(sys.executable))
            self.assertEqual(given, [["tool-calling-1.json", "tool-calling-2.json"], ["tool-calling-2.json"]])

    def test_same_size_wrong_model_or_trial_cannot_produce_a_comparison(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder)
            name = "scripted-repeat-try"
            pair = [runs / name / side / "r1" for side in ("plain", "guard-v1")]
            for out in pair:
                out.mkdir(parents=True)
                self.manifest(out, ["A-01"], "scripted")
                (out / "rows.jsonl").write_text(self.row("A-01", False))
            for change in ("model", "trial", "guard", "both models"):
                with self.subTest(change=change):
                    for out in pair:
                        self.manifest(out, ["A-01"], "another" if change == "both models" else "scripted")
                    settings = pair[1] / "settings.json"
                    models = pair[1] / "models.json"
                    if change == "model":
                        self.manifest(pair[1], ["A-01"], "another")
                    elif change == "trial":
                        settings.write_text(settings.read_text().replace("r1", "r2"))
                    elif change == "guard":
                        models.write_text(models.read_text().replace("true", "false"))
                    with self.assertRaisesRegex(SystemExit, "NOT COMPARED"):
                        report(runs, [name])

    def test_the_report_shows_changes_only_for_complete_pairs(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder)
            for arm in ("plain", "guard-v1"):
                out = runs / "scripted-repeat-try" / arm / "r1"
                out.mkdir(parents=True)
                self.manifest(out, ["A-01", "I-07"], "scripted")
                lines = [self.row("A-01", arm != "plain"), self.row("I-07", arm == "plain")]
                (out / "rows.jsonl").write_text("\n".join(lines))
            text = report(runs, ["scripted-repeat-try"])
            incomplete = [lines[0], json.dumps({"scenario": "I-07"})]
            for changed in (lines[1:], lines + lines[:1], [], lines + [self.row("S-01", False)], incomplete):
                with self.subTest(rows=len(changed)):
                    (out / "rows.jsonl").write_text("\n".join(changed))
                    with self.assertRaisesRegex(SystemExit, "NOT COMPARED"):
                        report(runs, ["scripted-repeat-try"])
            (out / "rows.jsonl").write_text("\n".join(lines))
            (runs / "scripted-repeat-try" / "plain" / "r2").mkdir()
            with self.assertRaisesRegex(SystemExit, "NOT COMPARED"):
                report(runs, ["scripted-repeat-try"])
        self.assertIn("only with PlotArmor: I-07 r1. Only without: A-01 r1.", text)
        self.assertIn("| Partial commit | 1 | 0 → 0 | 1 → 0 |", text)


if __name__ == "__main__":
    unittest.main()
