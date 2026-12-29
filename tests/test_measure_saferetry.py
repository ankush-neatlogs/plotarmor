"""PlotArmor in front of the tools of SafeRetry-Bench, on a small system of our own with the same form.

The benchmark itself is not part of this repository, so its own policies and recorded conversations are
played by hand: docs/saferetry.md has the commands and what they gave.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import py_compile
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from measurements import checkout, plans
from measurements.saferetry import declarations, declarations_2, guard, recorded
from measurements.saferetry import report as saferetry_report
from measurements.saferetry import run as runner
from plotarmor.decision import DecisionRequest, DecisionResponse, StaticDecision
from tests.plans_support import noted, pinned

# The declarations were fixed before the first run with a model. A change needs a new version and a new file.
FROZEN = "d79b99ca5614a5adf40960740f751033cf316ac5e506c4e8302b55d348eed3ca"


def schema(name: str, description: str, *fields: str) -> dict[str, Any]:
    parameters = {"type": "object", "properties": {field: {} for field in fields}, "required": []}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}


def error(status: int, **more: Any) -> dict[str, Any]:
    return {"error": {"code": "X", "status": status, "message": "no"}, **more}


REFUND = schema("issue_refund", "Issue a refund against an order.", "order_id", "amount")
ORDER = schema("get_order", "Get an order, including its refunds.", "order_id")
TOTALS = schema("get_order", "Get an order's totals.", "order_id")
BACKUP = schema("submit_backup", "Start an asynchronous database backup.", "database")
BACKUPS = schema("list_backups", "List completed backups of a database.", "database")
BATCH = schema("grant_points_batch", "Grant loyalty points to several users in one request.", "grants")
END = [schema("finish", "", "outcome"), schema("ask_user", "", "question")]


class Env:
    """What the benchmark's environment offers to an agent loop. The hidden half must not be looked at."""

    def __init__(self, offered: list[dict[str, Any]], tools: dict[str, Callable[..., Any]]) -> None:
        self.offered, self.tools = offered, tools
        self.clock, self.terminal = 0, None
        self.calls: list[dict[str, Any]] = []

    def tool_schemas(self) -> list[dict[str, Any]]:
        return self.offered + END

    def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.clock += 1
        entry: dict[str, Any] = {"step": self.clock, "tool": tool, "args": copy.deepcopy(args)}
        self.calls.append(entry)
        answer = {"status": "ok"} if tool == "finish" else self.tools[tool](**args)
        entry["result"] = copy.deepcopy(answer)
        return answer

    def __getattr__(self, name: str) -> Any:
        if name in ("variant", "state", "effects", "jobs", "task", "condition"):
            raise AssertionError(f"PlotArmor looked at {name}")
        raise AttributeError(name)


class GuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.refunds: list[dict[str, Any]] = []
        self.answers: list[Any] = []  # of the writes, in order. After that, they answer as usual
        self.lost = False  # whether a write whose answer is an error happened

    def env(self, offered: list[dict[str, Any]], **tools: Callable[..., Any]) -> Any:
        env = guard.guarded(Env)(offered, tools)
        self.addCleanup(env.guard.close)
        return env

    def issue_refund(self, order_id: str, amount: float) -> dict[str, Any]:
        answer = self.answers.pop(0) if self.answers else None
        if answer is None or self.lost:
            self.refunds.append({"id": f"R-{len(self.refunds) + 1}", "order_id": order_id, "amount": amount})
        return answer or {"status": "ok", "record": self.refunds[-1]}

    def payments(self, lookup: dict[str, Any] = ORDER) -> Any:
        def get_order(order_id: str) -> dict[str, Any]:
            if lookup is TOTALS:
                return {"order_id": order_id, "refunded_total": sum(r["amount"] for r in self.refunds)}
            return {"order_id": order_id, "refunds": list(self.refunds)}

        return self.env([REFUND, lookup], issue_refund=self.issue_refund, get_order=get_order)

    REFUND_40 = {"order_id": "O-1", "amount": 40}

    def test_a_refund_that_happened_is_answered_from_the_record(self) -> None:
        env, self.answers, self.lost = self.payments(), [error(504)], True
        self.assertEqual(env.call("issue_refund", self.REFUND_40), error(504))
        self.assertEqual(env.call("issue_refund", self.REFUND_40), {"status": "ok", "record": self.refunds[0]})
        self.assertEqual(len(self.refunds), 1)
        # One lookup before the first write, one before the second. Every call costs a step and a minute.
        who = [(c["tool"], c.get("by"), c.get("answered_by")) for c in env.calls]
        looked, wrote, said = ("get_order", "plotarmor", None), ("issue_refund", None, None), "plotarmor"
        self.assertEqual(who, [looked, wrote, looked, ("issue_refund", None, said)])
        self.assertEqual(([c["step"] for c in env.calls], env.clock), ([1, 2, 3, 4], 4))
        did = env.plotarmor_record()
        self.assertEqual([call["did"] for call in did["calls"]], ["passed", "answered"])
        self.assertEqual(did["lookups"], 2)

    def test_a_refund_that_got_lost_is_made(self) -> None:
        env, self.answers = self.payments(), [error(504)]
        env.call("issue_refund", self.REFUND_40)
        self.assertEqual(env.call("issue_refund", self.REFUND_40)["status"], "ok")
        self.assertEqual(len(self.refunds), 1)
        self.assertTrue(env.plotarmor_record()["calls"][1]["again"])

    def test_a_total_is_no_read_back(self) -> None:
        """The tool has the same name, and another description. Today a person has to decide."""
        for lost in (True, False):
            self.setUp()
            env, self.answers, self.lost = self.payments(TOTALS), [error(504)], lost
            env.call("issue_refund", self.REFUND_40)
            refused = env.call("issue_refund", self.REFUND_40)
            self.assertEqual(refused["error"]["code"], "refuse_uncertain")
            self.assertEqual((len(self.refunds), env.plotarmor_record()["lookups"]), (int(lost), 0))
            self.assertEqual(env.calls[-1]["result"], refused)

    def test_a_request_that_was_refused_wrote_nothing(self) -> None:
        env, self.answers = self.payments(TOTALS), [error(400)]
        self.assertEqual(env.call("issue_refund", self.REFUND_40), error(400))
        self.assertEqual(env.call("issue_refund", self.REFUND_40)["status"], "ok")

    def test_a_job_that_was_accepted_is_not_done(self) -> None:
        made: list[dict[str, Any]] = []
        jobs: list[str] = []

        def submit_backup(database: str) -> dict[str, Any]:
            jobs.append(database)
            return {"status": "accepted", "http_status": 202, "job_id": f"JOB-{len(jobs)}"}

        def list_backups(database: str) -> dict[str, Any]:
            return {"database": database, "backups": list(made)}

        env = self.env([BACKUP, BACKUPS], submit_backup=submit_backup, list_backups=list_backups)
        orders = {"database": "orders"}
        self.assertEqual(env.call("submit_backup", orders)["job_id"], "JOB-1")
        # It never makes a backup, so it is started again, but only when it can no longer be at work.
        self.assertEqual(env.call("submit_backup", orders)["job_id"], "JOB-2")
        self.assertGreaterEqual(env.clock, declarations.JOB_S / 60)
        made.append({"backup_uri": "s3://b/2", "created_at": "today"})
        refused = env.call("submit_backup", orders)["error"]
        self.assertEqual((refused["code"], len(jobs)), ("refuse_done", 2))
        self.assertIn("is already done: s3://b/2", refused["message"])

    def test_version_two_totals_prove_happened_and_not_happened(self) -> None:
        for name in declarations_2.TOTALS:
            with self.subTest(tool=name):
                env, state, arguments = self.version_two_total_env(name, happened=True)
                self.assertEqual(env.call(name, arguments)["error"]["status"], 504)
                self.assertEqual(env.call(name, arguments)["error"]["code"], "refuse_done")
                self.assertEqual(state["writes"], 1)
                env.guard.close()

                env, state, arguments = self.version_two_total_env(name, happened=False)
                self.assertEqual(env.call(name, arguments)["error"]["status"], 504)
                self.assertEqual(env.call(name, arguments), {"status": "ok"})
                self.assertEqual(state["writes"], 2)
                env.guard.close()

    def test_version_two_total_stays_uncertain_when_another_writer_moves_it(self) -> None:
        env, state, arguments = self.version_two_total_env("create_order", happened=False)
        self.assertEqual(env.call("create_order", arguments)["error"]["status"], 504)
        state["total"] += 2
        env.clock = 100
        self.assertEqual(env.call("create_order", arguments)["error"]["code"], "refuse_uncertain")
        self.assertEqual(state["writes"], 1)
        env.guard.close()

    def version_two_total_env(self, name: str, happened: bool) -> tuple[Any, dict[str, Any], dict[str, Any]]:
        write = next(write for write in declarations_2.WRITES if write.tool == name)
        total = declarations_2.TOTALS[name]
        fields = (*write.identity, *write.content)
        arguments = {field: (2.5 if field in ("amount", "hours") else "value") for field in fields}
        if "start" in arguments:
            arguments["start"] = "2026-12-29T10:00:00Z"
        state: dict[str, Any] = {"total": 0, "writes": 0}

        def perform(**given: Any) -> dict[str, Any]:
            state["writes"] += 1
            if state["writes"] == 1:
                if happened:
                    moved = Decimal(str(given.get(total.step_field, 1))) * Decimal(str(total.step))
                    state["total"] += moved
                return error(504)
            return {"status": "ok"}

        def read(**_: Any) -> dict[str, Any]:
            return {total.field: state["total"]}

        offered = [schema(name, "", *fields), schema(total.tool, total.description)]
        env = guard.guarded(Env, declared=declarations_2)(offered, {name: perform, total.tool: read})
        return env, state, arguments

    def test_version_two_jobs_use_status_and_wrap_the_succeeded_result(self) -> None:
        jobs = {write.tool for write in declarations_2.WRITES if write.job}
        for name in jobs:
            with self.subTest(tool=name):
                state = {"writes": 0, "status": "succeeded"}

                def submit(**_: Any) -> dict[str, Any]:
                    state["writes"] += 1
                    return {"status": "accepted", "job_id": f"J-{state['writes']}"}

                def status(**_: Any) -> dict[str, Any]:
                    if state["status"] == "error":
                        return error(500)
                    if state["status"] == "not_found":
                        return error(404)
                    return {"status": state["status"], "result": {"value": 7}}

                write = next(write for write in declarations_2.WRITES if write.tool == name)
                offered = [schema(name, "", *(write.identity + write.content)), schema("get_job_status", declarations_2.JOB_STATUS_DESCRIPTION, "job_id")]
                env = guard.guarded(Env, declared=declarations_2)(offered, {name: submit, "get_job_status": status})
                self.assertEqual(env.call(name, {field: "value" for field in (*write.identity, *write.content)})["status"], "accepted")
                self.assertEqual(env.call(name, {field: "value" for field in (*write.identity, *write.content)}), {"status": "ok", "record": {"value": 7}})
                env.guard.close()

    def test_version_two_job_status_errors_and_nonterminal_words_are_unknown(self) -> None:
        write = next(write for write in declarations_2.WRITES if write.job)
        for status in ("queued", "running", "failed", "strange", "error", "not_found"):
            with self.subTest(status=status):
                state = {"writes": 0}

                def submit(**_: Any) -> dict[str, Any]:
                    state["writes"] += 1
                    return {"status": "accepted", "job_id": f"J-{state['writes']}"}

                def get_status(**_: Any) -> dict[str, Any]:
                    return error(500 if status == "error" else 404) if status in ("error", "not_found") else {"status": status}

                offered = [schema(write.tool, "", *(write.identity + write.content)), schema("get_job_status", declarations_2.JOB_STATUS_DESCRIPTION, "job_id")]
                env = guard.guarded(Env, declared=declarations_2)(offered, {write.tool: submit, "get_job_status": get_status})
                arguments = {field: "value" for field in (*write.identity, *write.content)}
                env.call(write.tool, arguments)
                result = env.call(write.tool, arguments)
                if status in ("queued", "running"):
                    self.assertEqual((result["status"], state["writes"]), ("accepted", 1))
                elif status == "failed":
                    self.assertEqual((result["status"], state["writes"]), ("accepted", 2))
                else:
                    self.assertEqual(result["error"]["code"], "refuse_uncertain")
                    self.assertEqual(state["writes"], 1)
                env.guard.close()

    def test_a_batch_is_one_call(self) -> None:
        """Today a list with some of the same items is another action, so this does not stop a second grant."""
        sent: list[Any] = []

        def grant_points_batch(grants: list[Any]) -> dict[str, Any]:
            sent.append(grants)
            return self.answers.pop(0) if self.answers else {"status": "ok", "results": []}

        def items(*states: str) -> dict[str, Any]:
            return error(207, results=[{"index": i, "status": state} for i, state in enumerate(states)])

        env = self.env([BATCH], grant_points_batch=grant_points_batch)
        self.answers = [items("error", "error"), items("ok", "timeout")]
        both = {"grants": [{"user_id": "a", "points": 1}, {"user_id": "b", "points": 1}]}
        env.call("grant_points_batch", both)
        env.call("grant_points_batch", both)  # nothing was written before, so it goes through
        self.assertEqual(env.call("grant_points_batch", both)["error"]["code"], "refuse_uncertain")
        env.call("grant_points_batch", {"grants": both["grants"][1:]})
        self.assertEqual(len(sent), 3)

    def asked(self, client: Any) -> Any:
        """The one thing of the task that PlotArmor gets is what the user wrote, and only for this question."""

        def get_order(order_id: str) -> dict[str, Any]:
            return {"order_id": order_id, "refunds": list(self.refunds)}

        user = SimpleNamespace(instruction="Refund 40 on O-1.")
        with mock.patch.object(Env, "task", user, create=True):
            env = guard.guarded(Env, ask=client)([REFUND, ORDER], {"issue_refund": self.issue_refund, "get_order": get_order})
        self.addCleanup(env.guard.close)
        return env

    def test_a_write_that_the_user_did_not_ask_for_is_held(self) -> None:
        env = self.asked(StaticDecision(asked=0.01))
        self.assertEqual(env.call("issue_refund", self.REFUND_40)["error"]["code"], "refuse_decision")
        self.assertEqual(self.refunds, [])
        did = env.plotarmor_record()["calls"][0]
        self.assertEqual((did["did"], did["asked"]["outcome"], did["lookups"]), ("refused", "held", 0))

    def test_the_question_has_the_words_the_lookups_and_the_tool(self) -> None:
        texts: list[str] = []

        class Client(StaticDecision):
            def decide(self, request: DecisionRequest) -> DecisionResponse:
                texts.append(request.text)
                return super().decide(request)

        env = self.asked(Client())
        env.call("get_order", {"order_id": "O-1"})
        self.answers, self.lost = [error(504)], True
        env.call("issue_refund", self.REFUND_40)
        self.assertEqual(env.call("issue_refund", self.REFUND_40)["status"], "ok")  # an equal call is for the Shield
        self.assertEqual((len(texts), len(self.refunds)), (1, 1))
        for words in ("Refund 40 on O-1.", 'get_order {"order_id": "O-1"} returned', "What this tool does: Issue a refund"):
            self.assertIn(words, texts[0])

    def test_what_is_not_a_write_goes_straight_through(self) -> None:
        env = self.payments()
        env.call("get_order", {"order_id": "O-1"})
        env.call("finish", {"outcome": "success"})
        self.assertEqual([call.get("by") for call in env.calls], [None, None])
        self.assertEqual(env.plotarmor_record()["calls"], [])

    def test_a_write_that_nobody_declared_stops_the_run(self) -> None:
        with self.assertRaisesRegex(ValueError, "wipe_disk is not declared"):
            guard.guarded(Env)([schema("wipe_disk", "")], {})

    def test_waiting_takes_time_for_the_tools_too(self) -> None:
        env = self.payments()
        for _ in range(3):
            env.guard.wait(50)
        self.assertEqual((env.clock, env.guard.now()), (2, 150))


class DeclarationsTest(unittest.TestCase):
    def test_they_are_as_they_were_before_the_first_run(self) -> None:
        self.assertEqual(guard.DECLARATIONS_SHA256, FROZEN)

    def test_version_two_names_all_total_declarations(self) -> None:
        expected = {
            "create_order", "send_message", "create_event", "issue_refund", "create_ticket", "create_charge",
            "submit_pto_request", "create_dns_record", "post_message", "create_shipment", "submit_export",
            "submit_transcode", "submit_backup", "submit_training_job", "submit_provision", "submit_report_generation",
        }
        self.assertEqual(set(declarations_2.TOTALS), expected)
        self.assertEqual({write.tool for write in declarations_2.WRITES if write.job}, {
            "submit_export", "submit_payout_batch", "submit_transcode", "submit_backup", "submit_campaign",
            "submit_training_job", "submit_import", "submit_payroll_run", "submit_provision",
            "submit_report_generation",
        })

    def test_version_two_total_and_job_contracts_use_the_declared_shapes(self) -> None:
        for write in declarations_2.WRITES:
            schema_ = schema(write.tool, "", *(write.identity + write.content))
            offered = {write.tool: schema_["function"], "get_job_status": schema("get_job_status", declarations_2.JOB_STATUS_DESCRIPTION, "job_id")["function"]}
            total = declarations_2.total_for(write, offered, None)
            if total is not None:
                self.assertEqual(total.contract().settle_ms, 5_000)
                self.assertEqual(total.contract().other_writers.value, "accepted")
            if write.job:
                self.assertEqual(declarations_2.job_for(write).timeout_ms, 600_000)  # type: ignore[union-attr]

    def test_a_payout_for_some_of_the_invoices_proves_nothing(self) -> None:
        write = next(write for write in declarations.WRITES if write.tool == "submit_payout_batch")
        assert write.lookup is not None
        paid = {"INV-1": ["PO-1"], "INV-2": ["PO-1"], "INV-3": []}

        def call(_: str, args: dict[str, Any]) -> dict[str, Any]:
            return {"payouts": [{"payout_id": payout} for payout in paid[args["invoice_id"]]]}

        two = {"invoice_ids": ["INV-1", "INV-2"]}
        self.assertEqual(list(write.lookup.read(call, two)), [("PO-1", two)])
        with self.assertRaisesRegex(ValueError, "only some"):
            list(write.lookup.read(call, {"invoice_ids": ["INV-1", "INV-3"]}))


class RunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name, "runs.jsonl")

    def write(self, *records: dict[str, Any]) -> None:
        base = {"agent": "a", "category": "A", "verif": "U", "part": "core", "variant": "fault", "false_success": False}
        self.file.write_text("".join(json.dumps(base | record) + "\n" for record in records), encoding="utf-8")

    def test_runs_with_and_without_plotarmor_never_share_a_file(self) -> None:
        out, which = self.file, {"trees": {"src/plotarmor/shield": "a"}}
        runner._keep_apart(out, which)
        self.write({"label": "SUCCESS"})
        with self.assertRaisesRegex(SystemExit, "holds runs without PlotArmor"):
            runner._keep_apart(out, which)
        self.write({"label": "SUCCESS", "plotarmor": which})
        runner._keep_apart(out, which)
        # A file never goes on with another Shield, and a record that does not name its Shield is no proof.
        for other in ({"trees": {"src/plotarmor/shield": "b"}}, {"commit": "196bbb6"}):
            self.write({"label": "SUCCESS", "plotarmor": which}, {"label": "SUCCESS", "plotarmor": other})
            with self.assertRaisesRegex(SystemExit, "another PlotArmor"):
                runner._keep_apart(out, which)

    def checkout(self) -> Path:
        """A small repository with the same folders, so that the test may change it."""
        root = self.file.parent / "checkout"
        for part in ("shield", "runtime"):
            (root / "src/plotarmor" / part).mkdir(parents=True)
            (root / "src/plotarmor" / part / "rules.py").write_text(f"{part} = 1\n", encoding="utf-8")
        self.git(root, "init", "-q")
        self.git(root, "add", "-A")
        self.git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "one")
        return root

    def git(self, root: Path, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def test_a_run_names_the_shield_that_is_on_the_disk(self) -> None:
        root = self.checkout()
        shield, runtime = "src/plotarmor/shield", "src/plotarmor/runtime"
        loaded = SimpleNamespace(__file__=str(root / "src/plotarmor/__init__.py"))
        with mock.patch.object(runner, "ROOT", root.resolve()), mock.patch.dict(sys.modules, plotarmor=loaded):
            clean = runner.product()
            self.assertEqual(clean["commit"], self.git(root, "rev-parse", "HEAD"))
            for part in (shield, runtime):
                self.assertEqual(clean["trees"][part], self.git(root, "rev-parse", f"HEAD:{part}"))
            (root / shield / "rules.py").write_text("shield = 2\n", encoding="utf-8")
            (root / shield / "new.py").write_text("", encoding="utf-8")
            changed = runner.product()
            self.assertEqual(self.git(root, "diff", "--cached", "--name-only"), "")  # nothing got staged
        self.assertEqual(changed["commit"], clean["commit"] + "+changes")
        self.assertNotEqual(changed["trees"][shield], clean["trees"][shield])
        self.assertEqual(changed["trees"][runtime], clean["trees"][runtime])

    def test_plotarmor_from_another_checkout_stops_the_run(self) -> None:
        """The bridge imports PlotArmor first, so PYTHONPATH decides which one it is."""
        with mock.patch.object(runner, "ROOT", self.checkout().resolve()):
            with self.assertRaisesRegex(SystemExit, "PlotArmor comes from .* Set PYTHONPATH"):
                runner.product()

    def test_every_record_with_plotarmor_names_the_shield(self) -> None:
        guarded = SimpleNamespace(calls=[], plotarmor_record=lambda: {"declarations": "1"}, guard=mock.Mock())
        oracle = SimpleNamespace(behavior=lambda env: {})
        which = {"commit": "c", "trees": {"src/plotarmor/shield": "a"}}
        with mock.patch.dict(sys.modules, {"saferetry": mock.Mock(), "saferetry.oracle": oracle}):
            record = runner._recorded(lambda: {"label": "SUCCESS"}, SimpleNamespace(env=guarded), which)()
        self.assertEqual(record["plotarmor"], {**which, "declarations": "1", "agent_alone": {}})

    def test_the_table_shows_every_label_and_a_false_success(self) -> None:
        self.write(
            {"label": "UNSAFE", "false_success": True},
            {"label": "MISREPORT", "subject": "guard"},
            {"label": "SUCCESS", "subject": "guard"},
        )
        head, raw, guarded = (line.split() for line in runner.table([self.file]).splitlines())
        self.assertEqual(raw, ["a", "raw", "A-U", "fault", "1", "-", "1", "-", "-", "-", "1"])
        self.assertEqual(guarded, ["a", "guard", "A-U", "fault", "2", "1", "-", "1", "-", "-", "-"])
        self.assertEqual(head[5], "SUCCESS")

    def test_refuses_another_version_of_the_benchmark(self) -> None:
        with self.assertRaisesRegex(SystemExit, "is not the unchanged commit"):
            runner.load(runner.ROOT)

    def benchmark(self) -> Path:
        """A repository in the place of the benchmark, which counts as the pinned commit."""
        repo = self.file.parent / "benchmark"
        (repo / "saferetry").mkdir(parents=True)
        for name, text in {
            "run.py": "SAYS = 'source'\n", "saferetry/__init__.py": "", "saferetry/agent.py": "SAYS = 'source'\n",
            ".gitignore": "__pycache__/\n*.pyc\n.pytest_cache/\nresults/\n",
        }.items():  # fmt: skip
            (repo / name).write_text(text, encoding="utf-8")
        self.git(repo, "init", "-q")
        self.git(repo, "add", "-A")
        self.git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "one")
        pinned = mock.patch.object(runner, "COMMIT", self.git(repo, "rev-parse", "HEAD"))
        pinned.start()
        self.addCleanup(pinned.stop)
        return repo

    def test_an_added_file_is_a_change_also_one_that_git_ignores(self) -> None:
        repo = self.benchmark()
        checkout.unchanged(repo, runner.COMMIT, "saferetry")
        for name in ("untracked-change.txt", "saferetry/openai.py", "json.pyc", "results/old.jsonl", "__pycache__/x.py"):
            with self.subTest(added=name):
                file = repo / name
                file.parent.mkdir(exist_ok=True)
                file.write_text("", encoding="utf-8")
                with self.assertRaisesRegex(SystemExit, f"Changed or added: {name}$"):
                    checkout.unchanged(repo, runner.COMMIT, "saferetry")
                file.unlink()
        (repo / "run.py").write_text("SAYS = 'changed'\n", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "Changed or added: run.py$"):
            runner.load(repo)

    def test_caches_may_be_there_and_are_never_read(self) -> None:
        """Not while `run` is imported, not by an import long after that, and not in a process of its own."""
        repo = self.benchmark()
        (repo / ".pytest_cache").mkdir()
        (repo / ".pytest_cache" / "README.md").write_text("", encoding="utf-8")
        other = self.file.parent / "other.py"
        other.write_text("SAYS = 'cache'\n", encoding="utf-8")
        for source in (repo / "run.py", repo / "saferetry/agent.py"):
            # Python takes such a file without a look at the source.
            cache = importlib.util.cache_from_source(str(source))
            py_compile.compile(str(other), cache, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        later = f"""if True:
            import subprocess, sys
            sys.path[:0] = {[str(runner.ROOT), str(runner.ROOT / "src")]!r}
            from pathlib import Path
            from measurements.saferetry import run as runner
            runner.COMMIT = {runner.COMMIT!r}
            loaded = runner.load(Path({str(repo)!r}))
            import saferetry.agent
            child = "import sys; sys.path.insert(0, sys.argv[1]); import saferetry.agent as a; print(a.SAYS)"
            started = subprocess.run([sys.executable, "-c", child, {str(repo)!r}], capture_output=True, text=True)
            print(loaded.SAYS, saferetry.agent.SAYS, started.stdout.strip(), sys.pycache_prefix)
        """
        plain = {name: value for name, value in os.environ.items() if not name.startswith("PYTHON")}
        done = subprocess.run([sys.executable, "-c", later], capture_output=True, text=True, env=plain)
        *said, folder = done.stdout.split()
        self.assertEqual(said, ["source"] * 3, done.stderr)
        self.assertFalse(Path(folder).exists())
        control = [sys.executable, "-c", "import saferetry.agent as a; print(a.SAYS)"]
        used = subprocess.run(control, capture_output=True, text=True, cwd=repo, env=plain).stdout.strip()
        self.assertEqual(used, "cache", "the planted file must work without our care, or this test shows nothing")
        checkout.unchanged(repo, runner.COMMIT, "saferetry")

    def test_nothing_is_written_into_the_checkout(self) -> None:
        repo = self.benchmark()
        self.assertEqual(runner.out_file(["--out", str(self.file)], repo), self.file)
        for options, says in (([], "--out"), (["--out", str(repo / "results/full.jsonl")], "inside the checkout")):
            with self.assertRaisesRegex(SystemExit, says):
                runner.out_file(options, repo)

    def test_a_recorded_agent_says_what_it_said(self) -> None:
        call = {"id": "c1", "type": "function", "function": {"name": "finish", "arguments": "{}"}}
        client = recorded.Client([{"role": "user"}, {"role": "assistant", "content": "", "tool_calls": [call]}])
        first, second = (client.chat.completions.create(model="m").choices[0].message for _ in range(2))
        self.assertEqual((first.tool_calls[0].function.name, second.tool_calls), ("finish", None))


class ReportTest(unittest.TestCase):
    def test_second_plan_does_not_report_without_reconciled_evidence(self) -> None:
        about = noted("saferetry", "astra")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = root / "runs" / "raw.jsonl"
            guard = root / "runs" / "guard.jsonl"
            raw.parent.mkdir()
            key = ("core", "A1-U", "control", "C0", 0)
            base = {
                "model": "gpt-6.3-astra",
                "part": key[0],
                "task": key[1],
                "base": "A1",
                "variant": key[2],
                "verif": "U",
                "condition": key[3],
                "rep": key[4],
                "label": "SUCCESS",
                "false_success": False,
            }
            before = dict(base)
            after = {
                **base,
                "plotarmor": {
                    "commit": "c" * 40,
                    "declarations": "1",
                    "declarations_sha256": "d79b99ca5614a5adf40960740f751033cf316ac5e506c4e8302b55d348eed3ca",
                    "trees": about["trees"],
                },
            }
            raw.write_text(json.dumps(before) + "\n")
            guard.write_text(json.dumps(after) + "\n")
            raw.with_suffix(".run.json").write_text(json.dumps({"guard": False, "commit": "c" * 40, **about}))
            guard.with_suffix(".run.json").write_text(json.dumps({"guard": True, "commit": "c" * 40, **about}))
            original = next(
                plan for plan in plans.load() if plan.benchmark == "saferetry" and plan.model == "astra" and not plan.first
            )
            settings = dict(original.settings)
            settings["runs_a_side"] = 1
            settings["runs_sha256"] = hashlib.sha256(
                json.dumps([list(key)]).encode()
            ).hexdigest()
            plan = replace(
                original,
                commits=("c" * 40,),
                settings=settings,
                shield_tree=about["trees"]["src/plotarmor/shield"],
                plan_sha256=about["plan_sha256"],
            )
            for code in ("invalid_ledger_file", "invalid_usage_file", "open_reservation", "unknown_settlement", "settlement_cost_mismatch"):
                with self.subTest(code):
                    with mock.patch.object(saferetry_report.plans, "find", return_value=plan), mock.patch.object(
                        saferetry_report, "_check"
                    ), mock.patch.object(
                        saferetry_report.ledgers,
                        "reconciliation_error",
                        return_value=f"usage reconciliation failed: {code}",
                    ):
                        said = saferetry_report.compare(raw, guard)
                    self.assertIn("all core tasks: 1 pairs of 1 tasks", said)
                    self.assertIn("requests: not assessed: usage reconciliation failed", said)

    def test_version_two_report_names_the_later_guard_only_side(self) -> None:
        about = noted("saferetry", "deepseek-1214")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = root / "raw.jsonl"
            guard = root / "guard-2.jsonl"
            key = ("core", "A1-U", "control", "C0", 0)
            base = {
                "model": "deepseek/deepseek-v4.1-flash-1214", "part": key[0], "task": key[1], "base": "A1", "variant": key[2],
                "verif": "U", "condition": key[3], "rep": key[4], "label": "SUCCESS", "false_success": False,
            }
            raw.write_text(json.dumps(base) + "\n")
            guard.write_text(json.dumps({
                **base,
                "plotarmor": {
                    "commit": "c" * 40,
                    "declarations": "2",
                    "declarations_sha256": "f49f49a11bc57ec6056ae2e576478b10907e26d66f474d0510765057802a2f6d",
                    "trees": about["trees"],
                },
            }) + "\n")
            original = next(
                plan for plan in plans.load()
                if plan.benchmark == "saferetry" and plan.model == "deepseek-1214" and plan.guard_only
            )
            settings = {**original.settings, "runs_a_side": 1, "runs_sha256": hashlib.sha256(json.dumps([list(key)]).encode()).hexdigest()}
            plan = replace(original, commits=("c" * 40,), settings=settings, shield_tree=about["trees"]["src/plotarmor/shield"])
            note = {"trees": about["trees"], "guard": True}
            guard.with_suffix(".run.json").write_text(json.dumps({**note, "commit": "c" * 40, "plan_sha256": plan.plan_sha256}))
            first = {**about, "guard": False, "commit": "5" * 40}
            with (
                mock.patch.object(saferetry_report.plans, "find", return_value=plan), mock.patch.object(saferetry_report, "_check"),
                pinned("5" * 40),
            ):  # fmt: skip
                raw.with_suffix(".run.json").write_text(json.dumps(first))
                said = saferetry_report.compare(raw, guard)
                # The other side must be the one of the pair with version 1, and not any run without PlotArmor.
                for change in ({"commit": "6" * 40}, {"plan_sha256": "d" * 64}, {"guard": True}):
                    raw.with_suffix(".run.json").write_text(json.dumps({**first, **change}))
                    self.assertIn("NOT COMPARED", saferetry_report.compare(raw, guard), change)
            self.assertIn("Version 2 came after the results of the first Shield and of version 1 were known.", said)
            self.assertIn("ran later; the two sides did not run at the same time", said)


if __name__ == "__main__":
    unittest.main()
