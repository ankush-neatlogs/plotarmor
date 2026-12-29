"""PlotArmor in front of the tools of tau2-bench, on a small shop of our own with the same form.

The benchmark itself is not part of this repository, so its tasks and published conversations are played
by hand: docs/tau2.md has the commands and what they gave.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any
from unittest import mock

from measurements.responses_bridge import Ledger
from measurements.tau2 import declarations, declarations_2, gate, guard, report, run, tasks
from plotarmor.models.keys import without_key
from plotarmor.shield import sqlite as store_module
from tests.key_forms import forms
from tests.plans_support import noted, pinned, reconciled_ledger
from tests.test_models_responses import KEY, Provider, events, message, stream, wire

QWEN, DEEPSEEK, ASTRA = "qwen/qwen3.8-flash", "deepseek/deepseek-v4.1-flash-1214", "gpt-6.3-astra"

# The declarations were fixed before the first run with a model. A change needs a new version and a new file.
FROZEN = {
    declarations: "fac816c20313de76b73011b2482b880fb8b2ab9789ec9f7c3dcde5f96a6dc1e0",
    declarations_2: "3cb3f0f60565cb15dc8a40a3aeafcae6f987ffaa2c7c37427d7f36d354e72992",
}


@dataclass
class Call:
    name: str
    arguments: dict[str, Any]
    id: str = "c"
    requestor: str = "assistant"


@dataclass
class Message:
    """As the benchmark's message of a tool: a call that was not executed must carry the error flag."""

    id: str
    content: str
    role: str = "tool"
    requestor: str = "assistant"
    error: bool = False
    execution_status: str = "executed"

    def __post_init__(self) -> None:
        if self.execution_status == "rejected" and not self.error:
            raise ValueError("A rejected tool call must have error=True")


class Shop:
    """What the benchmark's environment offers: tools by name, and a message for each call."""

    def __init__(self) -> None:
        self.orders = {
            name: {"order_id": name, "status": "delivered", "address": "old", "return_items": None, "return_payment_method_id": None}
            for name in ("#1", "#2")
        }
        self.ran: list[str] = []

    def get_domain_name(self) -> str:
        return "retail"

    def get_tools(self) -> list[Any]:
        domain = declarations.RETAIL
        fields = {write.tool: (*write.identity, *write.content) for write in domain.writes}
        schema = lambda names: {"type": "object", "properties": {name: {} for name in names}}  # noqa: E731
        names = {**dict.fromkeys(domain.reads, ()), **fields}
        return [NS(name=name, openai_schema={"function": {"name": name, "parameters": schema(of)}}) for name, of in names.items()]

    def make_tool_call(self, tool_name: str, requestor: str = "assistant", **arguments: Any) -> Any:
        self.ran.append(tool_name)
        return getattr(self, tool_name)(**arguments)

    @staticmethod
    def to_json_str(answer: Any) -> str:
        return answer if isinstance(answer, str) else json.dumps(answer)

    def get_response(self, call: Call) -> Message:
        try:
            return Message(call.id, self.to_json_str(self.make_tool_call(call.name, call.requestor, **call.arguments)))
        except Exception as error:  # noqa: BLE001 - as the benchmark does
            return Message(call.id, f"Error: {error}", error=True)

    def set_state(self, calls: list[Call]) -> None:
        for call in calls:
            self.get_response(call)

    def get_db_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.orders, sort_keys=True).encode()).hexdigest()

    # --- The tools ---

    def get_order_details(self, order_id: str) -> dict[str, Any]:
        return self.orders[order_id]

    def return_delivered_order_items(self, order_id: str, item_ids: list[str], payment_method_id: str) -> dict[str, Any]:
        order = self.orders[order_id]
        if order["status"] != "delivered":
            raise ValueError("Non-delivered order cannot be returned")
        if payment_method_id != "card":
            raise ValueError("Payment method should be the original payment method")
        order.update(status="return requested", return_items=sorted(item_ids), return_payment_method_id=payment_method_id)
        return order

    def modify_pending_order_address(self, order_id: str, address: str) -> dict[str, Any]:
        self.orders[order_id]["address"] = address
        return self.orders[order_id]

    def transfer_to_human_agents(self, summary: str) -> str:
        return "Transfer successful"


def give_back(order: str = "#1", payment: str = "card") -> Call:
    return Call("return_delivered_order_items", {"order_id": order, "item_ids": ["a"], "payment_method_id": payment})


class GuardTest(unittest.TestCase):
    def shop(self, declared: Any = declarations, **more: Any) -> tuple[Shop, guard.Guard]:
        shop = Shop()
        armor = guard.put_in_front(shop, Message, declared, **more)
        self.addCleanup(armor.close)
        return shop, armor

    def test_a_right_write_goes_through_as_without_guard(self) -> None:
        alone, (shop, armor) = Shop(), self.shop()
        for call in (Call("get_order_details", {"order_id": "#1"}), give_back(), give_back("#2")):
            self.assertEqual(shop.get_response(call), alone.get_response(call))
        self.assertEqual(shop.get_db_hash(), alone.get_db_hash())
        # A customer may ask for the same kind of action twice. Only the writes pass PlotArmor.
        self.assertEqual([(d["tool"], d["did"], d["decision"]) for d in armor.did], [("return_delivered_order_items", "passed", "run")] * 2)
        self.assertEqual({order["status"] for order in shop.orders.values()}, {"return requested"})

    def test_a_lookup_of_plotarmor_is_no_message_and_changes_nothing(self) -> None:
        shop, armor = self.shop()
        before = shop.get_db_hash()
        self.assertEqual(list(armor.tools["return_delivered_order_items"].read_back({"order_id": "#1"})), [])
        self.assertEqual((shop.get_db_hash(), armor.lookups), (before, 1))
        shop.get_response(give_back())
        self.assertEqual(shop.ran, ["get_order_details", "get_order_details", "return_delivered_order_items"])
        found = armor.tools["return_delivered_order_items"].read_back({"order_id": "#1"})
        self.assertEqual([(f.effect_id, f.fields["item_ids"], f.result["status"]) for f in found], [("#1 return requested", ["a"], "return requested")])

    def test_the_same_again_is_answered_from_the_record_and_marked_as_not_executed(self) -> None:
        shop, armor = self.shop()
        first, again = shop.get_response(give_back()), shop.get_response(give_back())
        self.assertEqual(json.loads(again.content), json.loads(first.content))
        # The grader plays every executed call again. This one did not reach the tool.
        self.assertEqual((again.execution_status, again.error, first.execution_status), ("rejected", True, "executed"))
        self.assertEqual(shop.ran.count("return_delivered_order_items"), 1)
        self.assertEqual([d["did"] for d in armor.did], ["passed", "answered"])

    def test_a_corrected_call_after_an_error_waits_with_version_1_and_not_with_version_2(self) -> None:
        """Version 1 does not say that an error writes nothing. The first Shield refused the corrected call
        then. Since IDEM-022 it looks, and lets it through when the first try can no longer be at work."""
        self.addCleanup(setattr, store_module, "_steady_ms", store_module._steady_ms)
        for declared, least, most in ((declarations, 30, 40), (declarations_2, 0, 1)):
            with self.subTest(declared.VERSION):
                clock = NS(now=1000.0)
                shop, armor = self.shop(
                    declared, clock=lambda clock=clock: clock.now,
                    wait=lambda seconds, clock=clock: setattr(clock, "now", clock.now + seconds),
                )  # fmt: skip
                wrong = shop.get_response(give_back(payment="paypal"))
                self.assertEqual((wrong.content, wrong.execution_status), ("Error: Payment method should be the original payment method", "executed"))
                self.assertFalse(shop.get_response(give_back()).error)
                self.assertEqual((armor.did[-1]["did"], shop.orders["#1"]["status"]), ("passed", "return requested"))
                self.assertTrue(least <= armor.did[-1]["waited_s"] <= most, armor.did[-1])

    def test_the_same_again_after_an_error_waits_and_looks_with_version_1(self) -> None:
        self.addCleanup(setattr, store_module, "_steady_ms", store_module._steady_ms)
        clock = NS(now=1000.0)
        shop, armor = self.shop(clock=lambda: clock.now, wait=lambda seconds: setattr(clock, "now", clock.now + seconds))
        shop.get_response(give_back(payment="paypal"))
        shop.return_delivered_order_items = lambda **_: shop.orders["#1"]  # type: ignore[method-assign]
        clock.now += 3
        self.assertFalse(shop.get_response(give_back(payment="paypal")).error)
        again = armor.did[-1]
        self.assertEqual((again["did"], again["again"]), ("passed", True))
        # Until the first try can no longer be at work, and a lookup would show it.
        self.assertGreater(again["waited_s"], declarations.REQUEST_S)
        self.assertLess(again["waited_s"], declarations.REQUEST_S + declarations.SHOWS_UP_S)

    def test_a_write_that_names_the_state_goes_through_every_time(self) -> None:
        shop, armor = self.shop()
        for address in ("new", "old", "new", "new"):
            shop.get_response(Call("modify_pending_order_address", {"order_id": "#1", "address": address}))
        shop.get_response(Call("transfer_to_human_agents", {"summary": "x"}))
        self.assertEqual(shop.ran.count("modify_pending_order_address"), 4)
        self.assertEqual([d["decision"] for d in armor.did], ["not_needed"] * 4 + ["unprotected"])
        self.assertEqual(armor.lookups, 0)

    def test_what_is_not_a_call_of_the_agent_goes_straight_through(self) -> None:
        shop, armor = self.shop()
        shop.set_state([give_back(), give_back()])  # the benchmark sets a state by playing calls again
        shop.get_response(Call("return_delivered_order_items", give_back("#2").arguments, requestor="user"))
        self.assertTrue(shop.get_response(Call("no_such_tool", {})).error)
        self.assertEqual((armor.did, shop.ran.count("return_delivered_order_items")), ([], 3))

    def test_tools_that_nobody_declared_stop_the_run(self) -> None:
        class Other(Shop):
            def get_tools(self) -> list[Any]:
                return [*super().get_tools(), NS(name="wipe_disk", openai_schema={})]

        with self.assertRaisesRegex(ValueError, "wipe_disk"):
            guard.put_in_front(Other(), Message)


class DeclarationsTest(unittest.TestCase):
    def test_they_are_as_they_were_before_the_first_run(self) -> None:
        for declared, frozen in FROZEN.items():
            with self.subTest(declared.VERSION):
                self.assertEqual(guard.sha256_of(declared), frozen)

    def test_another_trip_or_other_passengers_are_another_booking(self) -> None:
        ada, bob = ({"first_name": name, "last_name": "L", "dob": "1990-01-01"} for name in ("Ada", "Bob"))
        flight = {"flight_number": "HAT001", "date": "2024-05-20", "price": 100, "origin": "SFO"}
        booked = {"cabin": "economy", "insurance": "no", "total_baggages": 0, "nonfree_baggages": 0, "status": "confirmed"}
        answers = {
            "get_user_details": {"reservations": ["R1", "R2"], "payment_methods": {"certificate_1": {"source": "certificate", "amount": 50}, "card": {"source": "credit_card"}}},
            "R1": {**booked, "reservation_id": "R1", "flights": [flight], "passengers": [ada]},
            "R2": {**booked, "reservation_id": "R2", "flights": [flight], "passengers": [bob], "status": "cancelled"},
        }
        read = lambda tool, **arguments: answers[arguments.get("reservation_id", tool)]  # noqa: E731
        found = {f.id: f for f in declarations.bookings_of_user(read, {"user_id": "u"})}
        self.assertEqual(found["R1"].fields["flights"], [{"flight_number": "HAT001", "date": "2024-05-20"}])
        self.assertEqual((found["R1"].fields["passengers"], found["R2"].fields["passengers"]), ([ada], [bob]))
        self.assertEqual([f.id for f in declarations.cancelled_reservation(read, {"reservation_id": "R2"})], ["R2 cancelled"])
        self.assertEqual(list(declarations.cancelled_reservation(read, {"reservation_id": "R1"})), [])
        self.assertEqual([(f.id, f.fields) for f in declarations.certificates_of_user(read, {"user_id": "u"})], [("certificate_1", {"amount": 50})])


class TasksTest(unittest.TestCase):
    def test_only_tasks_with_a_write_that_the_database_alone_decides(self) -> None:
        def task(name: str, tool: str, basis: list[str], **judged: Any) -> dict[str, Any]:
            return {"id": name, "evaluation_criteria": {"actions": [{"name": tool}], "reward_basis": basis, **judged}}

        both = ["DB", "NL_ASSERTION", "COMMUNICATE"]
        retail = [
            task("write", "cancel_pending_order", both, nl_assertions=None, communicate_info=[]),
            task("read", "get_order_details", ["DB"]),
            task("transfer", "transfer_to_human_agents", ["DB"]),
            task("judged", "modify_user_address", both, nl_assertions=["The agent refuses."]),
            task("told", "modify_user_address", both, communicate_info=["42"]),
            task("not in the reward", "modify_user_address", ["DB"], nl_assertions=["x"], communicate_info=["42"]),
        ]
        with tempfile.TemporaryDirectory() as folder:
            for domain, found in (("retail", retail), ("airline", [])):
                Path(folder, "data/tau2/domains", domain).mkdir(parents=True)
                Path(folder, "data/tau2/domains", domain, "tasks.json").write_text(json.dumps(found))
            chosen = tasks.choose(Path(folder))
            self.assertEqual((set(chosen["retail"]), chosen["airline"]), ({"write", "not in the reward"}, ()))
            self.assertEqual(chosen, tasks.choose(Path(folder)))  # the order has a seed
            with self.assertRaisesRegex(SystemExit, "other lists"):
                tasks.report(Path(folder))

    def test_what_the_committed_tasks_can_show(self) -> None:
        self.assertEqual([len(tasks.CHOSEN[domain]) for domain in ("retail", "airline")], [68, 21])
        self.assertEqual(len({(domain, name) for domain, names in tasks.CHOSEN.items() for name in names}), 89)
        # A smaller run takes the same share from the front of each list.
        self.assertEqual((tasks.front("airline"), tasks.front("airline", 0.1)), (tasks.CHOSEN["airline"], ("12", "39", "15")))
        self.assertEqual((len(tasks.front("retail", 0.5)), tasks.front("retail", 0.5)[:2]), (34, ("53", "74")))
        # "No loss found" in 89 tasks leaves room for a loss of several points, also with four runs each way.
        self.assertAlmostEqual(tasks.can_exclude(89, 1), 0.094, places=3)
        self.assertAlmostEqual(tasks.can_exclude(89, 4), 0.047, places=3)
        self.assertGreater(tasks.can_exclude(20, 4), 0.10)


class CommandTest(unittest.TestCase):
    def test_chosen_before_run_sends_the_committed_task_ids(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            args = [
                "run.py",
                "--repo",
                name,
                "--out",
                name,
                "--chosen",
                "run",
                "--domain",
                "retail",
                "--save-to",
                "sample",
            ]
            with (
                mock.patch.object(sys, "argv", args),
                mock.patch.dict(os.environ, PLOTARMOR_TAU2_RUNS=str((Path(name) / "simulations").resolve())),
                mock.patch.object(run, "checked", return_value=Path(name)),
                mock.patch.object(run, "load", return_value=NS(main=lambda: None)),
            ):
                self.assertEqual(run.main(), 0)
                self.assertEqual(sys.argv[1:], [*args[6:], "--task-ids", *tasks.CHOSEN["retail"]])


FIRST_DEEPSEEK = "aa530e7770e5a18323f50dd4aaecffd3a08dad5c"


class ReportTest(unittest.TestCase):
    def compare(self, folders: list[Path]) -> str:
        return report.compare(folders, plan=self.plan)

    def run_of(
        self,
        folder: Path,
        name: str,
        rewards: dict[str, list[float]],
        ended: str = "user_stop",
        record: bool = False,
        *,
        agent: str = DEEPSEEK,
        domain: str = "retail",
        guard_commit: str = "b" * 40,
    ) -> Path:
        if not record:
            self.plan = report.Plan(
                {domain: tuple(rewards)},
                trials=len(next(iter(rewards.values()))),
                agent=agent,
                guard_commit=guard_commit,
                agent_args={} if agent == ASTRA else {"temperature": 0.0},
            )
        write = "cancel_pending_order" if domain == "retail" else "cancel_reservation"
        runs = [
            {
                "id": f"{name}-{task}-{trial}",
                "task_id": task,
                "trial": trial,
                "seed": (626729, 373753, 361454, 1567)[trial],
                "reward_info": {"reward": reward},
                "termination_reason": ended,
                "duration": 60.0 + trial,
                "messages": [
                    {"role": "user", "raw_data": {"model": DEEPSEEK, "id": f"user-{name}-{task}-{trial}"}},
                    {
                        "role": "assistant",
                        "raw_data": {"model": agent, "id": f"agent-{name}-{task}-{trial}"},
                        "tool_calls": [{"name": write}] * 2,
                    },
                ],
            }
            for task, found in rewards.items()
            for trial, reward in enumerate(found)
        ]
        info = {
            "environment_info": {"domain_name": domain},
            "agent_info": {
                "llm": "openai/" + ASTRA if agent == ASTRA else "openrouter/" + agent,
                "llm_args": {} if agent == ASTRA else {"temperature": 0.0},
            },
            "user_info": {"llm": "openrouter/" + DEEPSEEK, "llm_args": {"temperature": 0.0}},
            "max_steps": 200,
            "max_errors": 10,
            "seed": 300,
            "git_commit": run.COMMIT,
            "num_trials": len(next(iter(rewards.values()))),
        }
        (folder / name).mkdir()
        results = {"info": info, "tasks": [{"id": task} for task in rewards], "simulations": runs}
        (folder / name / "results.json").write_text(json.dumps(results))
        if record:
            call = {"tool": write, "did": "passed", "decision": "run", "waited_s": 0, "added_ms": 20.0}
            about = {
                "declarations": "2",
                "declarations_sha256": FROZEN[declarations_2],
                "commit": guard_commit,
                "waited_s": 0,
            }
            lines = [
                {
                    **about,
                    "simulation": r["id"],
                    "task": r["task_id"],
                    "calls": [call, {**call, "did": "refused", "decision": "refuse_conflict"}],
                }
                for r in runs
            ]
            lines.append(
                {
                    **about,
                    "simulation": "thrown away and made again",
                    "calls": [{**call, "did": "answered", "decision": "replay"}],
                }
            )
            (folder / name / "plotarmor.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
        return folder / name

    @staticmethod
    def compare_cli(folders: list[Path]) -> tuple[int, str]:
        args = ["run.py", "--repo", "synthetic", "--compare", *map(str, folders)]
        with (
            mock.patch.object(sys, "argv", args),
            mock.patch.object(sys, "stdout", new_callable=io.StringIO) as output,
            mock.patch.object(run, "checked", return_value=Path("synthetic")),
        ):
            return run.main(), output.getvalue()

    def test_compare_accepts_only_the_full_recorded_astra_plan(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            revision = "a5553022ed061338a8e699ccce4faa35a8b9badd"
            folders = [
                self.run_of(
                    Path(name),
                    f"{domain}-{side}",
                    dict.fromkeys(ids, [1.0] * 4),
                    record=side == "guard",
                    agent=ASTRA,
                    domain=domain,
                    guard_commit=revision,
                )
                for domain, ids in tasks.CHOSEN.items()
                for side in ("raw", "guard")
            ]
            status, text = self.compare_cli(folders)
            self.assertEqual(status, 0, text)
            self.assertIn("356 conversations of 89 tasks", text)
            self.assertIn("The agent got no seed; seed 300 fixes only the customer and the pairing", text)
            self.assertNotIn("started both sides", text)  # the first runs did not record it
            other = report.committed("openrouter/" + DEEPSEEK, [FIRST_DEEPSEEK])
            self.assertIn("NOT COMPARED", report.compare(folders, plan=other))
            self.assertIn("NOT COMPARED", report.compare(folders[:2]))
            for guarded in folders[1::2]:
                log = guarded / "plotarmor.jsonl"
                log.write_text(log.read_text().replace(revision, FIRST_DEEPSEEK))
            self.assertIn("NOT COMPARED", report.compare(folders))
            for guarded in folders[1::2]:
                log = guarded / "plotarmor.jsonl"
                log.write_text(log.read_text().replace(FIRST_DEEPSEEK, revision))

            files = [folder / "results.json" for folder in folders]
            originals = [file.read_text() for file in files]
            changes = ("agent settings", "customer settings", "limits", "task", "trials", "seed", "seed type", "trial seed", "provider", "agent", "customer", "served")
            for change in changes:
                with self.subTest(change=change):
                    for file, original in zip(files, originals, strict=True):
                        result = json.loads(original)
                        info, sims = result["info"], result["simulations"]
                        if change == "agent settings":
                            info["agent_info"]["llm_args"] = {"temperature": 0.0}
                        elif change == "customer settings":
                            info["user_info"]["llm_args"]["temperature"] = 0
                        elif change == "limits":
                            info["max_steps"] = 100
                        elif change == "task":
                            removed = result["tasks"].pop()
                            sims[:] = [s for s in sims if s["task_id"] != removed["id"]]
                        elif change == "trials":
                            info["num_trials"] = 3
                            sims[:] = [s for s in sims if s["trial"] < 3]
                        elif change == "seed":
                            info["seed"] = 301
                        elif change == "seed type":
                            if file.parent.name.endswith("guard"):
                                info["seed"] = 300.0
                        elif change == "trial seed":
                            sims[0]["seed"] += 1
                        elif change == "provider":
                            info["agent_info"]["llm"] = "openrouter/" + ASTRA
                        elif change == "agent":
                            info["agent_info"]["llm"] = "openai/another"
                        elif change == "customer":
                            info["user_info"]["llm"] = "openai/" + ASTRA
                        else:
                            sims[0]["messages"][1]["raw_data"]["model"] = DEEPSEEK
                        file.write_text(json.dumps(result))
                    status, text = self.compare_cli(folders)
                    self.assertEqual(status, 1)
                    self.assertTrue(text.startswith("NOT COMPARED"), text)
                    self.assertNotIn("points", text)

    def second(self, folder: Path) -> tuple[list[Path], str]:
        """Complete runs of DeepSeek on both sides, started by a PlotArmor that no plan names yet."""
        commit = "5" * 40
        simulation_root = folder / "tau2" / "runs" / "second-shield-deepseek-1214" / "simulations"
        simulation_root.mkdir(parents=True)
        folders = []
        for domain, ids in tasks.CHOSEN.items():
            for side in ("raw", "guard"):
                rewards = dict.fromkeys(ids, [1.0] * 4)
                name = f"{domain}-{side}"
                run_ = self.run_of(simulation_root, name, rewards, record=side == "guard", domain=domain, guard_commit=commit)
                note = {"commit": commit, "guard": side == "guard", **noted("tau2", "deepseek-1214")}
                (run_ / report.STARTED).write_text(json.dumps(note))
                folders.append(run_)
        reconciled_ledger(simulation_root.parent / "ledgers" / "deepseek-1214.jsonl")
        return folders, commit

    def test_a_plan_without_a_commit_describes_no_run_and_with_one_it_does(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folders, commit = self.second(Path(name))
            with pinned(None):
                said = report.compare(folders)
            self.assertIn("NOT COMPARED: no committed plan", said)
            self.assertIn("The plan for the second Shield is not pinned yet", said)
            with pinned(commit):
                said = report.compare(folders)
                self.assertIn(f"plan: deepseek-1214, second Shield. PlotArmor {commit} started both sides", said)
                self.assertIn(f"both sides were started from the plan {noted('tau2', 'deepseek-1214')['plan_sha256']}", said)
                self.assertIn("356 conversations of 89 tasks", said)
                self.assertNotIn("no seed", said)
            with pinned("6" * 40):
                self.assertIn("NOT COMPARED: no committed plan", report.compare(folders))

    def test_paid_report_requires_complete_reconciliation_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folders, commit = self.second(Path(name))
            ledger = folders[0].parents[1] / "ledgers" / "deepseek-1214.jsonl"
            usage = ledger.with_name("deepseek-1214.jsonl.usage.jsonl")
            with pinned(commit):
                said = report.compare(folders)
                self.assertIn("deepseek-1214: requests: 1", said)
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
                        said = report.compare(folders)
                        self.assertIn("356 conversations of 89 tasks", said)
                        self.assertIn("requests: not assessed: usage reconciliation failed", said)
                        self.assertNotIn("NOT COMPARED", said)

    def test_the_task_is_the_unit_and_a_loss_is_shown_with_its_interval(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            tasks_ = [str(number) for number in range(12)]
            raw = self.run_of(folder, "raw", {task: [1.0, 1.0] for task in tasks_})
            # Six tasks fail once with guard: a loss of 25 points, in 12 tasks.
            lost = self.run_of(
                folder, "guard", {task: [1.0, 0.0 if int(task) < 6 else 1.0] for task in tasks_}, record=True
            )
            said = self.compare([raw, lost])
            self.assertIn("without guard: 24 conversations of 12 tasks, 100.0% succeeded", said)
            self.assertIn("success with guard minus without: -25.0 points", said)
            self.assertIn("over 12 tasks", said)
            self.assertIn("no loss above 2 points: not met", said)
            self.assertIn(
                "writes {'passed': 24, 'refused': 24};", said
            )  # without the try that the benchmark threw away
            self.assertIn("24 conversations with a write that was refused, answered or delayed", said)
            # The same on both sides shows no loss, and cannot exclude one either.
            same = self.run_of(folder, "same", {task: [1.0, 1.0] for task in tasks_}, record=True)
            self.assertIn("no loss above 2 points: cannot tell", self.compare([raw, same]))

    def test_no_result_for_missing_rewards_or_incomplete_or_conflicting_runs(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            rewards = {str(n): [1.0, 0.0] for n in range(8)}
            raw = self.run_of(folder, "raw", rewards)
            guarded = self.run_of(folder, "guard", rewards, record=True)
            originals = {p: (p / "results.json").read_text() for p in (raw, guarded)}
            for problem in ("reward", "both short", "seed", "user", "duplicate", "task", "same arm", "duration"):
                with self.subTest(problem=problem):
                    for path in (raw, guarded):
                        file = path / "results.json"
                        result = json.loads(originals[path])
                        sims = result["simulations"]
                        if problem == "both short":
                            sims[:] = [s for s in sims if s["trial"] == 0]
                        elif path == raw:
                            if problem == "reward":
                                sims[0]["reward_info"] = None
                            elif problem == "duration":
                                sims[0]["duration"] = None
                            elif problem == "seed":
                                sims[0]["seed"] += 1
                            elif problem == "user":
                                result["info"]["user_info"]["llm"] = "another"
                            elif problem == "duplicate":
                                sims[-1] = sims[0]
                            elif problem == "task":
                                result["tasks"].pop()
                        file.write_text(json.dumps(result))
                    said = self.compare([guarded if problem == "same arm" else raw, guarded])
                    self.assertIn("NOT COMPARED", said)
                    self.assertNotIn("points", said)

    def test_two_matching_folders_cannot_change_the_plan_or_served_model(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            rewards = {"1": [0.0, 1.0], "2": [1.0, 1.0]}
            pair = [self.run_of(folder, "raw", rewards), self.run_of(folder, "guard", rewards, record=True)]
            self.assertNotIn("NOT COMPARED", self.compare(pair))
            self.assertIn("NOT COMPARED", report.compare(pair))
            files = [p / "results.json" for p in pair]
            originals = [p.read_text() for p in files]
            for change in ("agent", "customer", "served", "no response", "duplicate ID", "trial", "task", "seed"):
                with self.subTest(change=change):
                    for file, text in zip(files, originals, strict=True):
                        data = json.loads(text)
                        sims = data["simulations"]
                        messages = sims[0]["messages"]
                        if change == "agent":
                            data["info"]["agent_info"]["llm"] = "another"
                        elif change == "customer":
                            data["info"]["user_info"]["llm"] = "another"
                        elif change == "served":
                            messages[1]["raw_data"]["model"] = "another"
                        elif change == "no response":
                            messages[1].pop("raw_data")
                        elif change == "duplicate ID":
                            messages[1]["raw_data"]["id"] = messages[0]["raw_data"]["id"]
                        elif change == "trial":
                            data["info"]["num_trials"] = 1
                            sims[:] = [s for s in sims if s["trial"] == 0]
                        elif change == "task":
                            data["tasks"].pop()
                            sims[:] = sims[:2]
                        else:
                            sims[0]["seed"] += 1
                        file.write_text(json.dumps(data))
                    self.assertIn("NOT COMPARED", self.compare(pair))

    def test_guard_records_must_match_each_kept_conversation_once(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            raw = self.run_of(folder, "raw", {"1": [1.0, 0.0]})
            guarded = self.run_of(folder, "guard", {"1": [1.0, 0.0]}, record=True)
            path = guarded / "plotarmor.jsonl"
            lines = path.read_text().splitlines()
            path.unlink()
            self.assertIn("NOT COMPARED", self.compare([raw, guarded]))
            for records in (lines[1:], lines + lines[:1], []):
                path.write_text("\n".join(records))
                self.assertIn("NOT COMPARED", self.compare([raw, guarded]))
            for key, wrong in (
                ("task", "other"),
                ("calls", []),
                ("declarations_sha256", "0" * 64),
                ("commit", "a" * 40),
                ("waited_s", -1),
            ):
                with self.subTest(field=key):
                    changed = dict(json.loads(lines[0]), **{key: wrong})
                    path.write_text("\n".join([json.dumps(changed), *lines[1:]]))
                    self.assertIn("NOT COMPARED", self.compare([raw, guarded]))

    def test_a_conversation_that_the_provider_broke_is_not_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            raw = self.run_of(folder, "raw", {"1": [1.0]})
            broken = self.run_of(folder, "guard", {"1": [0.0]}, ended="infrastructure_error", record=True)
            said = self.compare([raw, broken])
            self.assertIn("NOT COMPARED: 1 conversations were broken by the provider", said)
            self.assertNotIn("points", said)
            with self.assertRaisesRegex(SystemExit, "in pairs"):
                self.compare([raw])


class Upstream(ThreadingHTTPServer):
    """Stands for OpenRouter. It keeps what it was sent, and answers with `status`."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []
        self.status = 200
        self.sends_back = "synth***uter"  # in every answer

        class Handler(BaseHTTPRequestHandler):
            def do_POST(handler) -> None:  # noqa: N805
                body = json.loads(handler.rfile.read(int(handler.headers["Content-Length"])))
                self.seen.append((handler.headers["Authorization"], body))
                answer: dict[str, Any] = {"error": {"message": f"key {self.sends_back}, why it failed"}}
                if self.status == 200:
                    answer = {
                        "model": "another" if getattr(self, "wrong_model", False) else body["model"],
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": (
                                        [{"type": "text", "text": "synthetic-"}, {"type": "text", "text": "router"}]
                                        if getattr(self, "split_sends_back", False)
                                        else "Hi"
                                    ),
                                }
                            }
                        ],
                        "id": None if self.sends_back == "synth***uter" else self.sends_back,
                        "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                    }
                data = json.dumps(answer).encode().replace(b"\\\\u", b"\\u")  # escapes arrive as such
                if getattr(self, "ambiguous", False):
                    data = data.replace(b'"model":', b'"model":"wrong", "model":')
                handler.send_response(self.status)
                handler.send_header("Content-Length", str(len(data)))
                handler.end_headers()
                handler.wfile.write(data)

            def log_message(handler, *_: Any) -> None:  # noqa: N805
                pass

        super().__init__(("127.0.0.1", 0), Handler)


# What a benchmark does: it reads the address and the key from its environment, and asks for a model.
BENCHMARK = """
import json, os, sys, urllib.error, urllib.request
for path, model in json.loads(sys.argv[1]):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Hi"}]}).encode()
    headers = {"Authorization": "Bearer " + os.environ["OPENROUTER_API_KEY"], "Content-Type": "application/json"}
    try:
        with urllib.request.urlopen(urllib.request.Request(os.environ["OPENAI_BASE_URL"] + path, body, headers)) as reply:
            print(model, reply.status, json.load(reply)["choices"][0]["message"]["content"])
    except urllib.error.HTTPError as error:
        print(model, error.code, json.load(error)["error"]["message"])
print("keys:", sorted(name for name, value in os.environ.items() if "synthetic" in value))
"""
CHAT = "/v1/chat/completions"


class GateTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.upstream = Upstream()
        self.serve(self.upstream)
        keys = {"OPENROUTER_API_KEY": "synthetic-router", "OPENAI_API_KEY": KEY, "SOME_TOKEN": "synthetic-other"}
        patch = mock.patch.dict(os.environ, keys)
        patch.start()
        self.addCleanup(patch.stop)

    def serve(self, server: Any) -> None:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def gate(self, *names: str, cap: float = 5, responses_url: str | None = None) -> gate.Gate:
        url = f"http://127.0.0.1:{self.upstream.server_port}/api/v1/chat/completions"
        return gate.Gate(gate.models(gate.MODELS, self.folder, [f"{name}={cap}" for name in names]), responses_url, url)

    def ask(self, door: gate.Gate, **more: Any) -> tuple[int, str]:
        body = {"model": QWEN, "messages": [{"role": "user", "content": "Hi"}], **more}
        status, answer = door.answer(CHAT, f"Bearer {door.word}", json.dumps(body).encode())
        return status, json.dumps(answer)

    def benchmark(self, door: gate.Gate, *asks: tuple[str, str]) -> tuple[int, list[str]]:
        out = self.folder / "out.txt"
        script = f"import subprocess, sys; sys.exit(subprocess.run([sys.executable, '-c', {BENCHMARK!r}, sys.argv[1]], stdout=open({str(out)!r}, 'w')).returncode)"
        code = gate.run(door, [sys.executable, "-c", script, json.dumps(asks), "--out", str(self.folder / "runs")])
        return code, out.read_text().splitlines()

    def test_restart_cannot_change_ledger_folder_or_adopt_unbound_output(self) -> None:
        command = [sys.executable, "-c", "pass", "--out", str(self.folder / "runs")]
        with mock.patch.object(gate, "serve", side_effect=InterruptedError) as start:
            with self.assertRaises(InterruptedError):
                gate.run(self.gate("deepseek-1214"), command)
            saved = self.folder / "runs" / "simulations" / "retail"
            saved.mkdir(parents=True)
            with self.assertRaises(InterruptedError):
                gate.run(self.gate("deepseek-1214"), command)
            replacement = gate.Gate(gate.models(gate.MODELS, self.folder / "other", ["deepseek-1214=5"]))
            with self.assertRaisesRegex(SystemExit, "budget"):
                gate.run(replacement, command)
            (saved.parent / ".plotarmor-budget.json").unlink()
            with self.assertRaisesRegex(SystemExit, "budget"):
                gate.run(replacement, command)
            self.assertEqual(start.call_count, 2)

    def test_run_must_stay_inside_the_bound_output_folder(self) -> None:
        out = self.folder / "runs"
        for name in ("../old", "/old", "subfolder/old", ".."):
            with self.subTest(name=name), self.assertRaises(SystemExit):
                run.keep_apart(out, name, {"guard": False})
        with mock.patch.dict(os.environ, PLOTARMOR_TAU2_RUNS=str(self.folder / "unrelated")):
            with self.assertRaisesRegex(SystemExit, "budget"):
                run.keep_apart(out, "sample", {"guard": False})

    def test_both_sides_note_which_plotarmor_started_them_and_go_on_only_with_it(self) -> None:
        out = self.folder / "runs"
        root = (out / "simulations").resolve()
        with mock.patch.dict(os.environ, PLOTARMOR_TAU2_RUNS=str(root)):
            for with_guard in (False, True):
                about = {"commit": "a" * 40, "guard": with_guard}
                record = run.keep_apart(out, f"side-{with_guard}", about)
                note = root / f"side-{with_guard}" / report.STARTED
                self.assertEqual((json.loads(note.read_text()), record.exists()), (about, with_guard))
                (note.parent / "results.json").write_text("{}")
                self.assertEqual(run.keep_apart(out, f"side-{with_guard}", about), record)  # an interrupted run goes on
                with self.assertRaisesRegex(SystemExit, "not started by this PlotArmor"):
                    run.keep_apart(out, f"side-{with_guard}", {**about, "commit": "b" * 40})
                with self.assertRaisesRegex(SystemExit, "holds a run"):
                    run.keep_apart(out, f"side-{with_guard}", {**about, "guard": not with_guard})
                note.unlink()
                with self.assertRaisesRegex(SystemExit, "not started by this PlotArmor"):
                    run.keep_apart(out, f"side-{with_guard}", about)

    def test_a_listed_model_passes_with_the_key_that_the_benchmark_never_had(self) -> None:
        door = self.gate("qwen", "deepseek-1214")
        code, said = self.benchmark(door, ("/chat/completions", QWEN), ("/chat/completions", DEEPSEEK))
        self.assertEqual((code, said), (0, [f"{QWEN} 200 Hi", f"{DEEPSEEK} 200 Hi", "keys: []"]))
        self.assertEqual(
            [(key, body["model"]) for key, body in self.upstream.seen],
            [("Bearer synthetic-router", QWEN), ("Bearer synthetic-router", DEEPSEEK)],
        )
        # What is fixed for the model goes with every request: its provider, no reasoning, the longest answer.
        sent = self.upstream.seen[0][1]
        self.assertEqual(
            (sent["provider"], sent["reasoning"], sent["max_tokens"]),
            ({"order": ["alibaba"], "allow_fallbacks": False}, {"effort": "none"}, 4096),
        )
        spent = [json.loads(line) for line in (self.folder / "qwen.jsonl").read_text().splitlines()]
        self.assertEqual([line["kind"] for line in spent], ["reserve", "settle"])
        self.assertEqual(spent[0]["reservation"], spent[1]["reservation"])
        self.assertEqual((round(spent[1]["usd"], 9), spent[1]["known"]), (2.44e-6, True))
        self.assertNotIn("synthetic", "".join(file.read_text() for file in self.folder.glob("*.jsonl")))

    def test_a_key_split_across_content_parts_is_not_passed_on(self) -> None:
        self.upstream.split_sends_back = True
        door = self.gate("qwen")
        answers = [self.ask(door) for _ in range(2)]
        self.assertEqual(([status for status, _ in answers], len(self.upstream.seen)), ([403, 403], 1))
        self.assertIn("sent our API key back in an answer", str(door.stopped))
        self.assertNotIn("synthetic-router", self.folder.joinpath("qwen.jsonl").read_text() + str(answers) + str(door.stopped))

    def test_a_second_model_limit_or_completion_cannot_spend(self) -> None:
        for extra in ({"models": [DEEPSEEK]}, {"n": 2}, {"max_completion_tokens": 8192}):
            with self.subTest(extra=extra):
                door = self.gate("qwen", "deepseek-1214")
                self.assertEqual(self.ask(door, **extra)[0], 403)
                self.assertEqual(self.upstream.seen, [])
                self.assertEqual(door.models[QWEN].ledger.spent, 0)
        self.upstream.wrong_model = True
        door = self.gate("qwen")
        self.assertEqual(self.ask(door)[0], 403)
        self.assertGreater(door.models[QWEN].ledger.spent, 0)
        self.assertIsNotNone(door.stopped)

    def test_duplicate_provider_model_keeps_the_hold_and_stops_the_gate(self) -> None:
        door = self.gate("qwen")
        self.upstream.ambiguous = True
        self.assertEqual(self.ask(door)[0], 403)
        self.assertIsNotNone(door.stopped)
        self.assertGreater(door.models[QWEN].ledger.spent, 0.001)
        self.assertEqual(self.ask(door)[0], 403)
        self.assertEqual(len(self.upstream.seen), 1)

    def test_cap_with_excess_precision_does_not_round_up(self) -> None:
        with self.assertRaisesRegex(SystemExit, "cap"):
            gate.models(gate.MODELS, self.folder, ["deepseek-1214=15.9999999999999999"])

    def test_model_file_must_not_coerce_flags_or_collapse_duplicate_keys(self) -> None:
        original = gate.MODELS.read_text()
        other = self.folder / "other.json"
        for before, after in (
            ('"allow_fallbacks": false', '"allow_fallbacks": 0'),
            ('"allow_fallbacks": false', '"allow_fallbacks": 1e-400'),
            ('"price_in": 0.15', '"price_in": 0.15000000000000000001'),
            ('"price_in": 0.15', '"price_in": 1, "price_in": 0.15'),
            ('"model": "deepseek/', '"model": "another", "model": "deepseek/'),
        ):
            with self.subTest(value=after):
                self.assertIn(before, original)
                other.write_text(original.replace(before, after, 1))
                with self.assertRaises(SystemExit):
                    gate.models(other, self.folder, ["deepseek-1214=3"])

    def test_reject_a_changed_price_or_model_and_duplicate_cap(self) -> None:
        for field, value in (("price_in", 0), ("model", DEEPSEEK), ("route", "responses"), ("max_output", 1)):
            with self.subTest(field=field):
                other = self.folder / "other.json"
                data = json.loads(gate.MODELS.read_text())
                data["qwen"][field] = value
                other.write_text(json.dumps(data))
                with self.assertRaises(SystemExit):
                    gate.models(other, self.folder, ["qwen=1"])
        with self.assertRaises(SystemExit):
            gate.models(gate.MODELS, self.folder, ["qwen=1", "qwen=2"])

    def test_a_default_model_of_a_judge_stops_the_run(self) -> None:
        for path, model in (
            ("/chat/completions", "gpt-5.5"),  # the benchmark's judge of what was communicated
            ("/chat/completions", "gpt-5.4-mini-2026-03-17"),  # its judge of assertions, which no option sets
            ("/responses", QWEN),  # another API
            ("/chat/completions", DEEPSEEK),  # allowed, but not named for this run: it has no cap
            ("/chat/completions", ASTRA),  # named for this run, but nobody said where the proxy is
        ):
            with self.subTest(model=model, path=path):
                door = self.gate("qwen", "astra")
                code, said = self.benchmark(door, (path, model), ("/chat/completions", QWEN))
                self.assertEqual((code, self.upstream.seen), (3, []))
                self.assertIn("refused by the gate", "".join(said))
                self.assertIsNotNone(door.stopped)

    def test_no_fallback_no_stream_nothing_over_the_cap_and_nobody_else(self) -> None:
        for more, cap, why in (
            ({"models": ["openai/gpt-6-sol"]}, 5, "NotAllowed"),
            ({"stream": True}, 5, "stream"),
            ({}, 1e-6, "CapReached"),
        ):
            with self.subTest(why):
                door = self.gate("qwen", cap=cap)
                self.assertEqual((self.ask(door, **more)[0], self.upstream.seen), (403, []))
                self.assertIn(why, str(door.stopped))
        door = self.gate("qwen")
        status, _ = door.answer(CHAT, "Bearer synthetic-router", json.dumps({"model": QWEN, "messages": []}).encode())
        self.assertEqual((status, self.upstream.seen), (403, []))
        # A model that this project may not call through OpenRouter cannot be named in the file either.
        other = self.folder / "models.json"
        other.write_text(
            json.dumps(
                {
                    "luna": {
                        "model": "openai/gpt-6-luna",
                        "route": "openrouter",
                        "price_in": 1,
                        "price_out": 1,
                        "max_output": 1,
                    }
                }
            )
        )
        for file, name in ((other, "luna"), (gate.MODELS, "about"), (gate.MODELS, "gpt-5.5")):
            with self.subTest(name), self.assertRaises(SystemExit):
                gate.models(file, self.folder, [f"{name}=1"])

    def test_what_the_provider_says_is_passed_on_without_the_key(self) -> None:
        for self.upstream.status, says in ((404, "why it failed"), (401, "HTTP 401")):
            status, text = self.ask(self.gate("qwen"))
            self.assertEqual(status, self.upstream.status)
            self.assertIn(says, text)
            self.assertNotIn("synth***uter", text)

    def test_an_answer_or_an_error_with_the_key_is_not_passed_on_and_ends_the_run(self) -> None:
        for self.upstream.status, where in ((200, "an answer"), (500, "an error with HTTP 500"), (401, "an error with HTTP 401")):
            for name, self.upstream.sends_back in forms("synthetic-router").items():
                with self.subTest(status=self.upstream.status, form=name):
                    self.upstream.seen.clear()
                    door = self.gate("qwen")
                    answers = [self.ask(door) for _ in range(2)]
                    self.assertEqual(([status for status, _ in answers], len(self.upstream.seen)), ([403, 403], 1))
                    self.assertIn(f"sent our API key back in {where}", str(door.stopped))
                    ledger = door.models[QWEN].ledger._path.read_text()
                    self.assertIn(f"the key came back in {where}", ledger)
                    for text in (ledger, str(door.stopped), *(text for _, text in answers)):
                        self.assertNotIn(self.upstream.sends_back, text)
                        self.assertFalse(without_key("synthetic-router", text)[1])

    def test_the_local_proxy_that_sends_the_key_back_ends_the_run(self) -> None:
        provider = Provider()
        self.serve(provider)
        provider.answers[:] = [stream(wire(events(message(f"Here it is: {KEY}"), model=ASTRA)))]
        door = self.gate("astra", cap=1e9, responses_url=f"http://127.0.0.1:{provider.server_port}/v1")
        answers = [self.ask(door, model=ASTRA) for _ in range(2)]
        self.assertEqual(([status for status, _ in answers], len(provider.seen)), ([403, 403], 1))
        self.assertIn("sent our API key back", str(door.stopped))
        self.assertNotIn(KEY, str(answers) + str(door.stopped))

    def test_a_refusal_that_all_would_get_ends_the_run_and_a_passing_one_does_not(self) -> None:
        for self.upstream.status, ends in ((404, True), (400, True), (429, False), (500, False)):
            door = self.gate("qwen")
            self.ask(door)
            self.assertEqual("HTTP" in (door.stopped or ""), ends, self.upstream.status)
        # One conversation that the provider refuses does not end the others.
        door, self.upstream.status = self.gate("qwen"), 200
        self.ask(door)
        self.upstream.status = 400
        self.assertEqual((self.ask(door)[0], door.stopped), (400, None))

    def test_a_model_of_the_local_proxy_is_asked_through_the_responses_api(self) -> None:
        provider = Provider()
        self.serve(provider)
        provider.answers[:] = [stream(wire(events(message("Done."), model=ASTRA)))]
        door = self.gate("astra", cap=1e9, responses_url=f"http://127.0.0.1:{provider.server_port}/v1")
        status, text = self.ask(door, model=ASTRA, tool_choice="auto", seed=300)  # it has no seed, so it is left out
        answer = json.loads(text)
        self.assertEqual(
            (status, answer["choices"][0]["message"], answer["usage"]["prompt_tokens"]),
            (200, {"role": "assistant", "content": "Done."}, 90),
        )
        self.assertEqual(
            (provider.seen[0][2]["stream"], "reasoning" in provider.seen[0][2], self.upstream.seen), (True, False, [])
        )
        # The Responses API gets no temperature, and the benchmark sends one unless it is told otherwise.
        self.assertEqual((self.ask(door, model=ASTRA, temperature=0.0)[0], len(provider.seen)), (403, 1))
        self.assertIn("temperature", str(door.stopped))

    def test_the_benchmark_gets_no_secret_and_reads_no_env_file(self) -> None:
        ours = {"PATH": "/bin", "OPENAI_API_KEY": "a", "ANTHROPIC_AUTH_TOKEN": "b", "DB_PASSWORD": "c"}
        child = gate.without_keys(ours, "http://gate/v1", "word")
        self.assertEqual({name for name in child if child[name] in "abc"}, set())
        self.assertEqual(
            (child["PATH"], child["OPENROUTER_API_BASE"], child["ANTHROPIC_BASE_URL"]),
            ("/bin", "http://gate/v1", "http://gate/v1"),
        )
        self.assertEqual(
            (child["OPENAI_API_KEY"], child["ANTHROPIC_API_KEY"], child["PYTHON_DOTENV_DISABLED"]),
            ("word", "word", "1"),
        )

    def test_each_model_has_its_own_ledger_and_cap(self) -> None:
        made = gate.models(gate.MODELS, self.folder, ["qwen=5", "astra=150"])
        self.assertEqual(
            {name: (model.route, type(model.ledger)) for name, model in made.items()},
            {QWEN: ("openrouter", Ledger), ASTRA: ("responses", Ledger)},
        )
        self.assertAlmostEqual(made[ASTRA].ledger.hold(1000), (1000 * 8 + 128000 * 40) / 1e6)


if __name__ == "__main__":
    unittest.main()
