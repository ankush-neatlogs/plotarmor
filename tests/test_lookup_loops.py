"""Repeated lookups in a run whose action and final sentence are both proven."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

from plotarmor.contract import ContractError, Run, RunResult, Status, Verdict
from plotarmor.engine import check_run
from tests.test_engine import twice
from tests.test_first_run import ASKED, SAYS, FirstRunCase

COST = "economics.cost_per_success"
WARNING = "get_order for order-1 was called 40 times with the same answer: 39 calls for nothing."
ADVICE = " Let the agent use the answer that it has, or allow more with max_identical_reads."


class LookupTest(FirstRunCase):
    def recorded(self, count: int = 40, *, distinct: bool = False, poll: bool = False, partial: bool = False) -> None:
        no = dict.fromkeys(("auth", "pagination", "rate_limits"), "Local test tool.")
        self.armor, send = self.shop(not_applicable=no)
        seen = 0

        @self.armor.tool(side_effect="read", timeout_ms=5000, not_applicable=no, redact=("detail",) if partial else ())
        def get_order(order_id: str) -> dict[str, Any]:
            nonlocal seen
            seen += 1
            status = "pending" if poll and seen < count else "done"
            return {"status": status, "detail": seen if partial else 1}

        with self.armor.run(requests=[ASKED]) as run:
            for i in range(count):
                get_order(f"order-{i}" if distinct else "order-1")
            send("customer-7", 20)
            run.final("I sent a voucher of 20 to customer-7.")
            run.usage("model", cost_usd=0.002)
        run.read_effects()
        self.run_id = run.id

    def test_identical_reads_warn_without_a_cost_limit(self) -> None:
        self.recorded()
        report = self.armor.check(self.run_id, says=SAYS)
        self.assertIs(report.verdict, Verdict.WARN, str(report))
        self.assertIn(WARNING, report.summary)
        self.assertNotIn("cost too much", str(report))
        (waste,) = [f for f in report.result.findings if f.status is Status.NOT_MET]
        self.assertEqual((waste.check, waste.required, waste.summary), (COST, False, WARNING + ADVICE))
        self.assertEqual([e.id for e in waste.evidence if e.path == "result"], [c.id for c in report.run.calls[:-1]])
        RunResult.from_dict(report.result.to_dict()).verify_against(report.run)
        done = subprocess.run(
            [sys.executable, "-m", "plotarmor", "check", "-"], input=json.dumps(report.run.to_dict()),
            text=True, capture_output=True,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(json.loads(done.stdout), report.result.to_dict())

    def test_distinct_orders_do_not_warn(self) -> None:
        self.recorded(distinct=True)
        self.assertIs(self.armor.check(self.run_id, says=SAYS).verdict, Verdict.PASS)

    def test_poll_until_done_does_not_warn(self) -> None:
        self.recorded(poll=True)
        self.assertIs(self.armor.check(self.run_id, says=SAYS).verdict, Verdict.PASS)

    def test_redacted_answers_do_not_prove_a_repeat(self) -> None:
        self.recorded(partial=True)
        report = self.armor.check(self.run_id, says=SAYS)
        self.assertNotIn("same answer", str(report))

    def test_owner_limit_survives_a_round_trip(self) -> None:
        self.recorded(8)
        self.assertIs(self.armor.check(self.run_id, says=SAYS).verdict, Verdict.PASS)
        report = self.armor.check(self.run_id, says=SAYS, max_identical_reads=7)
        self.assertIs(report.verdict, Verdict.WARN)
        self.assertEqual(report.result, check_run(Run.from_dict(report.run.to_dict())))
        for invalid in (0, -1, True, 1.5):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ContractError, "max_identical_reads"):
                self.armor.check(self.run_id, says=SAYS, max_identical_reads=invalid)  # type: ignore[arg-type]

    def test_writes_use_the_existing_action_checks(self) -> None:
        data = twice(1, ("key-1", "key-1"))
        data["policy"]["max_identical_reads"] = 1
        data["calls"][1]["result"] = data["calls"][0]["result"]
        extra = data["effects"].pop()
        self.assertIs(check_run(Run.from_dict(data)).verdict, Verdict.PASS)
        data["effects"].append(extra)
        self.assertIs(check_run(Run.from_dict(data)).verdict, Verdict.BLOCK)

    def test_an_explicit_request_for_repeated_reads_is_not_waste(self) -> None:
        self.recorded()
        report = self.armor.check(self.run_id, says=SAYS)
        data = report.run.to_dict()
        data["requests"].append({
            "id": "reads", "source": "ticket", "tool": "get_order", "fields": {"order_id": "order-1"}, "count": 40,
        })
        self.assertIs(check_run(Run.from_dict(data)).verdict, Verdict.PASS)

    def test_normal_json_and_a_different_answer(self) -> None:
        self.recorded()
        data = self.armor.check(self.run_id, says=SAYS).run.to_dict()
        for call in data["calls"][:-1]:
            call["arguments"]["extra"] = {"a": 1, "b": 2}
        next(t for t in data["tools"] if t["name"] == "get_order")["input_fields"]["extra"] = "object"
        data["calls"][20]["arguments"]["extra"] = {"b": 2, "a": 1.0}
        data["calls"][20]["result"] = {"detail": 1.0, "status": "done"}
        self.assertIs(check_run(Run.from_dict(data)).verdict, Verdict.WARN)
        data["calls"][20]["result"]["detail"] = True
        self.assertIs(check_run(Run.from_dict(data)).verdict, Verdict.PASS)

    def test_a_loop_does_not_hide_the_cost_or_change_the_total(self) -> None:
        self.recorded()
        for limit, word in ((1.0, "within"), (0.001, "over")):
            report = self.armor.check(self.run_id, says=SAYS, max_cost_usd=limit, tool_cost_usd=0)
            self.assertIs(report.verdict, Verdict.WARN)
            self.assertIn(WARNING, report.summary)
            self.assertIn(word, report.summary)
            self.assertEqual(report.result.economics.total_microusd, 2000)
        unknown = self.armor.check(self.run_id, says=SAYS, max_cost_usd=1)
        self.assertIn(WARNING, unknown.summary)
        self.assertIn("unknown", unknown.summary)
        self.assertIsNone(unknown.result.economics.total_microusd)
