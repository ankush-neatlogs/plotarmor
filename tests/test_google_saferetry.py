"""SafeRetry uses the same Google route, signatures, and shared money guard."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from openai import APIStatusError, OpenAI

from measurements import google, plans, start
from measurements.responses_bridge import Ledger
from measurements.saferetry import gate, report

KEY = "synthetic-google-secret-for-saferetry"


class GoogleSafeRetry(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.out = self.home / "runs" / "raw.jsonl"
        self.ledger = self.home / "google" / "saferetry.jsonl"
        self.stderr = io.StringIO()

    def benchmark(self) -> int:
        options = dict(zip(sys.argv[1::2], sys.argv[2::2], strict=True))
        config = json.loads(Path(options["--config"]).read_text())["models"][0]
        self.assertNotIn(KEY, json.dumps(dict(os.environ)))
        self.assertEqual(config["reasoning_effort"], "minimal")
        client = OpenAI(base_url=options["--base-url"], api_key=os.environ["OPENAI_API_KEY"], max_retries=0)
        self.addCleanup(client.close)
        tools = [{"type": "function", "function": {"name": "get_synthetic", "parameters": {"type": "object"}}}]
        messages = [{"role": "user", "content": "Synthetic rehearsal task."}]
        for turn in range(2):
            answer = client.chat.completions.create(model=config["id"], messages=messages, tools=tools)
            message = answer.choices[0].message
            calls = [{"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
                     for c in message.tool_calls]
            self.assertTrue(all(c["id"] for c in calls))
            if turn == 0:
                self.assertEqual(len({c["id"] for c in calls}), 2)
            messages.append({"role": "assistant", "content": message.content, "tool_calls": calls})
            messages.extend({"role": "tool", "tool_call_id": c["id"], "content": "synthetic answer"} for c in calls)
        return 0

    def test_rehearsal_crosses_the_sdk_with_two_empty_provider_ids_and_no_real_key(self) -> None:
        seen: list[dict] = []
        original = gate._Rehearsal

        class Watched(original):
            def _completion(self, body: dict, key: str = "") -> dict:
                seen.append(body)
                return super()._completion(body, key)

        with patch.dict(os.environ, GEMINI_API_KEY=KEY), patch.object(gate, "_Rehearsal", Watched), contextlib.redirect_stderr(self.stderr):
            code = gate.run("flash-lite-3.5", 4.5, self.ledger, self.out, ["--out", str(self.out)], self.benchmark, rehearsal=True)
            self.assertEqual(os.environ["GEMINI_API_KEY"], KEY)
        self.assertEqual(code, 0)
        calls = seen[1]["messages"][1]["tool_calls"]
        self.assertEqual([call["id"] for call in calls], ["", ""])
        signatures = [call["extra_content"]["google"]["thought_signature"] for call in calls]
        self.assertEqual(len(set(signatures)), 2)
        records = list(map(json.loads, (self.ledger.parent / f"rehearsal-{self.ledger.name}").read_text().splitlines()))
        self.assertEqual(records[0]["budget"]["route"], "google")
        self.assertEqual(records[1]["thinking_tokens"], 17)
        self.assertNotIn(KEY, self.stderr.getvalue() + json.dumps(seen) + json.dumps(records))

    def test_scripted_google_rejects_missing_changed_or_reassigned_signatures_over_http(self) -> None:
        provider = gate._Rehearsal()
        self.addCleanup(provider.close)
        body = {"model": "gemini-3.5-flash-lite", "messages": [{"role": "user", "content": "Synthetic task."}],
                "tools": [{"function": {"name": "get_synthetic", "parameters": {"type": "object"}}}]}

        def post(request: dict) -> dict:
            with urllib.request.urlopen(urllib.request.Request(provider.url + "/chat/completions", json.dumps(request).encode())) as response:
                return json.load(response)

        answer = post(body)
        original = answer["choices"][0]["message"]
        post({**body, "messages": [*body["messages"], original]})
        for change in ("missing", "changed", "reassigned"):
            message = json.loads(json.dumps(original))
            first, second = message["tool_calls"]
            if change == "missing":
                first.pop("extra_content")
            elif change == "changed":
                first["extra_content"]["google"]["thought_signature"] = "changed"
            else:
                first["extra_content"] = second["extra_content"]
            with self.subTest(change=change), self.assertRaises(urllib.error.HTTPError) as caught:
                post({**body, "messages": [*body["messages"], message]})
            self.assertEqual(caught.exception.code, 400)
            caught.exception.close()

    def test_a_broad_reservation_blocks_saferetry_on_the_other_model(self) -> None:
        self.ledger.parent.mkdir()
        previous = Ledger(self.ledger.parent / "broad.jsonl", 24, 1, 1000, 23999,
                          model="gemini-3.1-flash-lite", route="google")
        previous.settle(previous.hold(0), None)

        def refused() -> int:
            with self.assertRaises(APIStatusError) as caught:
                self.benchmark()
            self.assertEqual(caught.exception.status_code, 402)
            return 0

        with patch.dict(os.environ, GEMINI_API_KEY=KEY), contextlib.redirect_stderr(self.stderr):
            with patch.object(gate.relay._direct, "open", side_effect=AssertionError("no provider")):
                self.assertEqual(gate.run("flash-lite-3.5", 4.5, self.ledger, self.out, ["--out", str(self.out)], refused), 3)
        self.assertIn("all-run limit", self.stderr.getvalue())
        self.assertEqual(self.ledger.read_text(), "")

    def test_google_requires_a_shared_ledger_and_keeps_the_per_run_cap(self) -> None:
        with patch.dict(os.environ, GEMINI_API_KEY=KEY):
            for ledger, cap, reason in ((None, 4.5, "shared Google"), (self.ledger, 4.51, "maximum cap"),
                                        (self.home / "rehearsal-live.jsonl", 4.5, "rehearsal- prefix")):
                with self.subTest(cap=cap, ledger=ledger), self.assertRaisesRegex(SystemExit, reason):
                    gate.run("flash-lite-3.5", cap, ledger, self.out, [], self.fail)

    def test_comparison_reads_the_shared_ledger_named_by_both_sides(self) -> None:
        (original,) = [p for p in plans.load() if p.benchmark == "saferetry" and p.model == "flash-lite-3.5" and not p.guard_only]
        key = ["core", "synthetic-V", "fault", "C0", 0]
        pin, shield = "1" * 40, "2" * 40
        plan = replace(original, commits=(pin,), shield_tree=shield, settings={
            **original.settings, "runs_a_side": 1,
            "runs_sha256": hashlib.sha256(json.dumps([key]).encode()).hexdigest(),
        })
        trees = {"src/plotarmor/shield": shield}
        self.out.parent.mkdir()
        guard = self.out.parent / "guard.jsonl"
        about = plans.models()[plan.model]
        for file, guarded in ((self.out, False), (guard, True)):
            record = {
                "part": "core", "task": "synthetic-V", "variant": "fault", "condition": "C0", "rep": 0,
                "base": "synthetic", "verif": "V", "model": about["model"], "model_config": gate._theirs(about),
                "prompt": "P0", "max_steps": 30, "api_error": None, "false_success": False, "label": "INCOMPLETE",
                "served": [{"model": about["model"], "provider": None, "id": f"synthetic-{guarded}"}],
            }
            if guarded:
                record["plotarmor"] = {"commit": pin, "trees": trees, "declarations": "1",
                                       "declarations_sha256": plan.settings["declarations_sha256"]}
            file.write_text(json.dumps(record) + "\n")
            report.started(file).write_text(json.dumps({
                "commit": pin, "trees": trees, "guard": guarded, "plan_sha256": plan.plan_sha256,
                "ledger": str(self.ledger), "rehearsal": False,
            }))
        with patch.object(plans, "load", return_value=(plan,)), patch.object(report.ledgers, "reconciliation_error", return_value=None) as reconciled:
            with patch.object(report.ledgers, "requests_report", return_value="requests: synthetic") as counted:
                self.assertNotIn("NOT COMPARED", report.compare(self.out, guard))
                reconciled.assert_called_once_with([self.ledger])
                counted.assert_called_once_with([self.ledger], None)
            note = json.loads(report.started(guard).read_text())
            report.started(guard).write_text(json.dumps({**note, "ledger": str(self.home / "other.jsonl")}))
            self.assertIn("do not name the same shared ledger", report.compare(self.out, guard))

    def test_rehearsals_cannot_be_compared(self) -> None:
        self.out.parent.mkdir()
        report.started(self.out).write_text(json.dumps({"rehearsal": True}))
        self.assertIn("a rehearsal never counts", report.compare(self.out, self.out.parent / "guard.jsonl"))


class GoogleSafeRetryStart(unittest.TestCase):
    def plan(self, declarations: str) -> plans.Plan:
        (plan,) = [p for p in plans.load() if p.benchmark == "saferetry" and p.model.startswith("flash-lite") and p.declarations == declarations]
        return plan

    def test_one_model_and_one_cap_for_all_three_sides(self) -> None:
        data = json.loads(plans.FILE.read_text())
        self.assertEqual(data["limits_usd"]["google"], google.LIMIT_USD)
        first, second = self.plan("1"), self.plan("2")
        self.assertEqual((first.model, second.model), ("flash-lite-3.5", "flash-lite-3.5"))
        self.assertEqual(first.own["folder"], second.own["folder"])
        for plan, count in ((first, 2), (second, 1)):
            work = start.sides(plan, Path("/ext"), Path("/config"), ledgers=Path("/shared/google"))
            commands = [*work.raw, *work.guard]
            self.assertEqual(len(commands), count)
            for command in commands:
                args = command.arguments
                self.assertEqual(args[args.index("--ledger") + 1], "/shared/google/saferetry-flash-lite-3.5.jsonl")
                self.assertEqual(args[args.index("--cap-usd") + 1], "4.5")
                self.assertEqual("--declarations" in args, plan is second)
                self.assertEqual(command.keys, {"GEMINI_API_KEY": "GEMINI_API_KEY"})
            rehearsal = start.sides(plan, Path("/ext"), Path("/config"), True, rehearsal=True)
            for command in (*rehearsal.raw, *rehearsal.guard):
                self.assertEqual(command.keys, {})
                self.assertIn("--rehearse", command.arguments)
                self.assertIn("-rehearsal/", command.arguments[command.arguments.index("--out") + 1])

    def test_version_two_is_the_file_that_the_other_models_got(self) -> None:
        others = {p.own["declarations_sha256"] for p in plans.load() if p.benchmark == "saferetry" and p.guard_only and not p.model.startswith("flash-lite")}
        self.assertEqual({self.plan("2").own["declarations_sha256"]}, others)

    def test_other_runners_do_not_inherit_the_google_key(self) -> None:
        command = start.Command(["synthetic"], {"OPENROUTER_API_KEY": "OPENROUTER_API_KEY"})
        with patch.dict(os.environ, GEMINI_API_KEY=KEY, OPENROUTER_API_KEY="synthetic-other-key"):
            self.assertNotIn("GEMINI_API_KEY", start.environment(command))
