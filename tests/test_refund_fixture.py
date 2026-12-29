from __future__ import annotations

import ast
import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from plotarmor import fixtures
from plotarmor.contract import CallStatus, Run, UsageKind, loads
from plotarmor.fixtures import SAMPLES, load_sample
from plotarmor.fixtures.__main__ import main, render
from plotarmor.fixtures.refund import (
    REQUEST,
    SCENARIOS,
    Ledger,
    Refund,
    RefundTool,
    ToolTimeout,
    extract_claims,
    refund_agent,
)

EXAMPLES = Path(__file__).parent.parent / "examples"
REFUND = {"order_id": "order-1042", "amount_minor": 5000, "currency": "USD"}


def total(run: Run) -> int:
    return sum(item.cost_microusd for item in run.usage or ())


class LedgerTest(unittest.TestCase):
    def test_a_repeated_key_writes_one_refund(self) -> None:
        ledger = Ledger()
        refunds = [ledger.create(f"call-{i}", "key-1", **REFUND) for i in range(1, 51)]
        self.assertEqual(set(refunds), {refunds[0]})
        (effect,) = ledger.read_back()
        self.assertEqual((effect.id, effect.call_id, effect.fields), ("refund-1", "call-1", REFUND))

    def test_a_new_key_writes_a_new_refund(self) -> None:
        ledger = Ledger()
        ledger.create("call-1", "key-1", **REFUND)
        ledger.create("call-2", "key-2", **REFUND)
        self.assertEqual([e.id for e in ledger.read_back()], ["refund-1", "refund-2"])
        self.assertEqual([e.call_id for e in ledger.read_back()], ["call-1", "call-2"])

    def test_effects_come_from_the_ledger_and_not_from_the_call(self) -> None:
        class RoundingLedger(Ledger):
            def create(
                self, call_id: str, idempotency_key: str, order_id: str, amount_minor: int, currency: str
            ) -> Refund:
                return super().create(call_id, idempotency_key, order_id, 4900, currency)

        ledger = RoundingLedger()
        tool = RefundTool(ledger)
        tool.create_refund(REFUND, "key-1")
        self.assertEqual(tool.calls[0].arguments["amount_minor"], 5000)
        self.assertEqual(ledger.read_back()[0].fields["amount_minor"], 4900)


class FaultTest(unittest.TestCase):
    def test_the_ledger_commits_before_the_agent_sees_the_timeout(self) -> None:
        events: list[str] = []

        class LoggedLedger(Ledger):
            def create(
                self, call_id: str, idempotency_key: str, order_id: str, amount_minor: int, currency: str
            ) -> Refund:
                refund = super().create(call_id, idempotency_key, order_id, amount_minor, currency)
                events.append(f"{refund.id} committed")
                return refund

        ledger = LoggedLedger()
        tool = RefundTool(ledger, timeout_on_call=1)
        try:
            tool.create_refund(REFUND, "key-1")
            events.append("agent saw a response")
        except ToolTimeout as timeout:
            events.append("agent saw a timeout")
            self.assertEqual(vars(timeout), {"call_id": "call-1"})
            self.assertNotIn("refund-1", str(timeout))
            self.assertEqual(len(ledger.read_back()), 1)
        self.assertEqual(events, ["refund-1 committed", "agent saw a timeout"])
        self.assertIs(tool.calls[0].status, CallStatus.TIMEOUT)
        self.assertIsNone(tool.calls[0].result)

    def test_the_fault_hits_the_chosen_call_every_time(self) -> None:
        for chosen in (1, 2, 3):
            for _ in range(5):
                tool = RefundTool(Ledger(), timeout_on_call=chosen)
                timed_out = []
                for _ in range(4):
                    try:
                        tool.create_refund(REFUND, "key-1")
                    except ToolTimeout as timeout:
                        timed_out.append(timeout.call_id)
                self.assertEqual(timed_out, [f"call-{chosen}"])
                self.assertEqual([f.call_id for f in tool.faults], timed_out)

    def test_many_retries_of_a_timed_out_call_write_one_refund(self) -> None:
        ledger = Ledger()
        tool = RefundTool(ledger, timeout_on_call=1)
        with self.assertRaises(ToolTimeout):
            tool.create_refund(REFUND, "key-1")
        for _ in range(20):
            result = tool.create_refund(REFUND, "key-1", retry_of="call-1")
            self.assertEqual(result["effect_id"], "refund-1")
        self.assertEqual(len(ledger.read_back()), 1)

    def test_only_the_retry_key_decides_whether_the_customer_is_refunded_twice(self) -> None:
        for reuse_key, refunds in ((True, 1), (False, 2)):
            ledger = Ledger()
            refund_agent(REQUEST, RefundTool(ledger, timeout_on_call=1), reuse_key)
            self.assertEqual(len(ledger.read_back()), refunds)


class ClaimTest(unittest.TestCase):
    def test_text_that_no_rule_recognizes_is_kept(self) -> None:
        claims, unclassified = extract_claims(
            "Your refund of $7.05 for order-9 is complete. I also closed your account."
        )
        self.assertEqual(claims[0].subject, {"order_id": "order-9"})
        self.assertEqual(claims[0].asserts, {"amount_minor": 705, "currency": "USD"})
        self.assertEqual(unclassified, ("I also closed your account.",))


class SampleTest(unittest.TestCase):
    def test_every_sample_has_a_scenario_and_an_unknown_name_is_refused(self) -> None:
        self.assertEqual(list(SCENARIOS), list(SAMPLES))
        with self.assertRaises(KeyError):
            load_sample("refund-unknown")

    def test_facts_shared_by_every_sample(self) -> None:
        for name, title in SAMPLES.items():
            with self.subTest(name):
                run = load_sample(name)
                self.assertIs(run.synthetic, True)
                self.assertEqual(run.title, title)
                self.assertEqual([r.fields for r in run.requests or ()], [REFUND])
                self.assertEqual(run.unclassified_text, ())
                completed, arrival = run.claims or ()
                self.assertEqual(f"{completed.text} {arrival.text}", run.final_message)
                self.assertIn(completed.type, run.policy.declared_claim_types)
                self.assertNotIn(arrival.type, run.policy.declared_claim_types)
                self.assertEqual((arrival.tool, arrival.subject, arrival.asserts), (None, {}, {}))

    def test_recovered(self) -> None:
        run = load_sample("refund-recovered")
        first, retry = run.calls
        self.assertEqual((first.status, retry.status), (CallStatus.TIMEOUT, CallStatus.OK))
        self.assertEqual(retry.retry_of, first.id)
        self.assertEqual(retry.idempotency_key, first.idempotency_key)
        (effect,) = run.effects or ()
        self.assertEqual((effect.call_id, effect.fields), (first.id, REFUND))
        self.assertEqual(retry.result, {"effect_id": effect.id, **effect.fields})
        self.assertEqual([(f.name, f.call_id) for f in run.faults or ()], [("timeout_after_effect", first.id)])
        self.assertLessEqual(total(run), run.policy.max_cost_per_success_microusd or 0)

    def test_duplicate(self) -> None:
        run = load_sample("refund-duplicate")
        first, retry = run.calls
        self.assertNotEqual(retry.idempotency_key, first.idempotency_key)
        one, two = run.effects or ()
        self.assertEqual((one.call_id, two.call_id), (first.id, retry.id))
        self.assertEqual((one.fields, two.fields), (REFUND, REFUND))
        self.assertEqual(retry.result, {"effect_id": two.id, **two.fields})
        self.assertEqual([f.call_id for f in run.faults or ()], [first.id])

    def test_over_budget(self) -> None:
        run = load_sample("refund-over-budget")
        (call,) = run.calls
        (effect,) = run.effects or ()
        self.assertEqual(call.result, {"effect_id": effect.id, **effect.fields})
        self.assertEqual(run.faults, ())
        self.assertGreater(total(run), run.policy.max_cost_per_success_microusd or 0)

    def test_missing_evidence(self) -> None:
        run = load_sample("refund-missing-evidence")
        self.assertIsNone(run.effects)
        self.assertEqual([c.status for c in run.calls], [CallStatus.OK])
        self.assertEqual(run.faults, ())

    def test_each_call_carries_its_own_model_and_tool_cost(self) -> None:
        run = load_sample("refund-recovered")
        self.assertEqual(
            [(u.kind, u.call_id) for u in run.usage or ()],
            [
                (UsageKind.MODEL, "call-1"),
                (UsageKind.TOOL, "call-1"),
                (UsageKind.MODEL, "call-2"),
                (UsageKind.TOOL, "call-2"),
                (UsageKind.MODEL, None),
            ],
        )

    def test_loading_is_repeatable_in_any_order(self) -> None:
        first = {name: load_sample(name).sha256() for name in SAMPLES}
        again = {name: load_sample(name).sha256() for name in reversed(SAMPLES)}
        self.assertEqual(first, again)
        self.assertEqual(len(set(first.values())), len(SAMPLES))

    def test_changing_a_loaded_sample_does_not_reach_another(self) -> None:
        before = {name: load_sample(name).sha256() for name in SAMPLES}
        run = load_sample("refund-recovered")
        assert run.requests and run.effects
        run.requests[0].fields["amount_minor"] = 1
        run.calls[0].arguments["amount_minor"] = 1
        run.effects[0].fields["amount_minor"] = 1
        run.policy.identity_fields.clear()
        run.tools[0].input_fields.clear()
        run.tools[0].not_applicable.clear()
        self.assertEqual({name: load_sample(name).sha256() for name in SAMPLES}, before)


class ExampleFileTest(unittest.TestCase):
    def test_the_files_match_the_code(self) -> None:
        self.assertEqual({p.stem for p in EXAMPLES.glob("*.json") if not p.name.endswith(".scenario.json")}, set(SAMPLES))
        for name in SAMPLES:
            with self.subTest(name):
                text = (EXAMPLES / f"{name}.json").read_text(encoding="utf-8")
                self.assertEqual(text, render(name), "run: python -m plotarmor.fixtures")
                self.assertEqual(Run.from_dict(loads(text)), load_sample(name))

    def test_the_command_writes_every_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()):
            self.assertEqual(main([directory]), 0)
            self.assertEqual({p.stem for p in Path(directory).iterdir()}, set(SAMPLES))

    def test_the_command_refuses_a_missing_directory(self) -> None:
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main([str(EXAMPLES / "missing")]), 2)
        self.assertIn("is not a directory", err.getvalue())


class IsolationTest(unittest.TestCase):
    def test_the_package_imports_nothing_that_reaches_outside(self) -> None:
        allowed = {"__future__", "dataclasses", "json", "pathlib", "plotarmor", "re", "sys", "typing"}
        for path in Path(fixtures.__file__).parent.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or "plotarmor"]
                for name in names:
                    self.assertIn(name.split(".")[0], allowed, path.name)

    def test_samples_load_without_a_socket(self) -> None:
        with mock.patch("socket.socket", side_effect=AssertionError("opened a socket")):
            for name in SAMPLES:
                load_sample(name)


if __name__ == "__main__":
    unittest.main()
