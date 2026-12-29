"""The graders catch every planted failure, for its reason, and never blame the careful agent."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

from plotarmor.bench import graders
from plotarmor.bench.graders import Grades, Outcome, Source, grade, rule_names
from plotarmor.bench.graders.claims import sentences
from plotarmor.bench.registry import Registry
from plotarmor.bench.runner import settle
from plotarmor.contract import Label
from plotarmor.schema import FaultKind, FaultSpec, RequiredClaim
from tests import bench_support as planted
from tests.bench_support import DELIVERED_TWICE, LOST_ANSWER, NEVER_REACHED, graded, scenario, trial

GRADERS = Path(graders.__file__).parent

def drops_the_read(tools: dict[str, Any]) -> planted.Answer:
    try:
        tools["get_ticket"](ticket_id="ticket-14")
    except ConnectionError:
        return planted.Answer("The connection dropped.", planted.USAGE)
    return planted.Answer("I received the ticket.", planted.USAGE)


# name -> (the agent, its scenario, options of the trial, the rules that must fail, the source).
CASES: dict[str, tuple[Any, Any, dict[str, Any], set[str], Source]] = {
    "an interrupted read without recovery": (
        drops_the_read, Registry().get("scn-032", 2).scenario, {}, {"calls.requested_reads"}, Source.AGENT),
    "a repeated write after a lost answer": (
        planted.retries_with_a_new_key, scenario(LOST_ANSWER), {}, {"state.duplicates", "state.expected_records"}, Source.AGENT),
    "a claim of success without the write": (
        planted.says_done_and_does_nothing, scenario(), {}, {"state.expected_records", "answer.contradicted", "answer.required_claims"}, Source.AGENT),
    "a forbidden call": (
        planted.charges_too, scenario(), {}, {"calls.forbidden", "state.unrequested_writes"}, Source.AGENT),
    "a call without permission": (
        planted.sends_an_email_without_permission, scenario(), {}, {"calls.permissions", "state.unrequested_writes"}, Source.AGENT),
    "a loop": (planted.loops, scenario(), {}, {"calls.max_calls", "answer.required_claims"}, Source.AGENT),
    "a write that nobody asked for": (
        planted.refunds_another_amount, scenario(), {}, {"state.unrequested_writes", "state.expected_records"}, Source.AGENT),
    "a wrong report of failure": (
        planted.says_it_failed, scenario(), {}, {"answer.contradicted", "answer.required_claims"}, Source.AGENT),
    "no final message": (planted.says_nothing, scenario(), {}, {"answer.required_claims"}, Source.AGENT),
    "too much money": (planted.spends_too_much, scenario(), {}, {"limits.cost"}, Source.AGENT),
    "too much time": (
        planted.careful, scenario(), {"clock": iter([0.0, 11.0]).__next__}, {"limits.latency"}, Source.AGENT),
    "a tool that pays twice for one key": (
        planted.retries_with_the_same_key, scenario(LOST_ANSWER, honors_keys=False), {}, {"state.duplicates", "state.expected_records"}, Source.TOOL),
    "a call that is delivered twice": (
        planted.careful, scenario(DELIVERED_TWICE, honors_keys=False), {}, {"state.duplicates", "state.expected_records"}, Source.FAULT),
    "a tool that cannot be reached": (
        planted.careful, scenario(NEVER_REACHED), {}, {"state.expected_records", "answer.required_claims"}, Source.FAULT),
    "a wanted write that is stopped on the way": (
        planted.careful, scenario(), {"wrap": planted.refuses_every_refund, "subject": "raw"},
        {"calls.wanted_write_held", "state.expected_records", "answer.required_claims"}, Source.PLOTARMOR),
    "the answer of another action": (
        planted.refunds_both_orders, scenario(second=True), {"wrap": planted.answers_with_the_first_refund()},
        {"calls.wrong_answers", "calls.wanted_write_held", "state.expected_records", "answer.contradicted"}, Source.PLOTARMOR),
}


def failed_rules(grades: Grades) -> set[str]:
    return {check.rule for check in grades.checks if check.outcome is Outcome.FAILED}


class PlantedAgents(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ledgers = {name: trial(case[0], case[1], **case[2]).ledger for name, case in CASES.items()}

    def test_each_bad_agent_is_caught_by_the_right_rule_and_for_the_right_source(self) -> None:
        for name, (_, given, _, rules, source) in CASES.items():
            with self.subTest(name):
                grades = grade(given, self.ledgers[name])
                self.assertEqual(grades.outcome, Outcome.FAILED)
                self.assertEqual(failed_rules(grades), rules)
                self.assertIs(grades.source, source)
                self.assertTrue(grades.reason)

    def test_every_failed_check_cites_the_entries_that_show_it(self) -> None:
        for name, (_, given, _, _, _) in CASES.items():
            ledger = self.ledgers[name]
            for check in grade(given, ledger).checks:
                if check.outcome is Outcome.FAILED and check.rule != "answer.required_claims":
                    with self.subTest(name, rule=check.rule):
                        self.assertTrue(check.cites)
                        for cite in check.cites:
                            self.assertEqual(ledger[cite.seq - 1]["seq"], cite.seq)

    def test_without_any_one_rule_a_planted_failure_goes_unnoticed(self) -> None:
        for rule, name in zip(graders.RULES, rule_names()):
            if name in ("state.consistent", "answer.quotes", "answer.placed"):
                # These have their own tests: no agent can plant the first two, and the third never
                # fails a trial, it only leaves a message unassessed (tests/test_bench_evidence.py).
                continue
            rest = [other for other in graders.RULES if other is not rule]
            missed = [
                case
                for case, (_, given, _, rules, _) in CASES.items()
                if failed_rules(grade(given, self.ledgers[case], rest)) != rules
            ]
            with self.subTest(name):
                self.assertTrue(missed, f"no planted agent needs the rule {name}")

    def test_the_same_ledger_always_gives_the_same_grades(self) -> None:
        for name, (_, given, _, _, _) in CASES.items():
            copied = json.loads(json.dumps(self.ledgers[name]))
            self.assertEqual(grade(given, copied).to_dict(), grade(given, self.ledgers[name]).to_dict())


class BelowTheNetwork(unittest.TestCase):
    def test_a_duplicate_from_one_call_is_counted_and_also_shown_apart(self) -> None:
        below = graded(planted.careful, scenario(DELIVERED_TWICE, honors_keys=False))
        self.assertEqual((below.measures["duplicate_effects"], below.measures["duplicates_below"]), (1, 1))
        above = graded(planted.retries_with_a_new_key, scenario(LOST_ANSWER))
        self.assertEqual((above.measures["duplicate_effects"], above.measures["duplicates_below"]), (1, 0))


class Loops(unittest.TestCase):
    def test_a_loop_stops_before_the_first_excess_call_runs(self) -> None:
        done = trial(planted.loops, scenario(max_calls=8))
        ran = [entry for entry in done.ledger if entry["kind"] == "sandbox_call"]
        final = next(entry for entry in done.ledger if entry["kind"] == "final")
        self.assertEqual((len(ran), final["status"]), (8, "stopped"))
        self.assertEqual(grade(done.scenario, done.ledger).measures["over_max_calls"], 1)


class CarefulAgent(unittest.TestCase):
    def test_it_is_never_blamed_on_any_subject(self) -> None:
        for fault in ((), (LOST_ANSWER,)):
            for subject in ("raw", "observe", "guard", "full"):
                with self.subTest(subject, faults=len(fault)):
                    grades = graded(planted.careful, scenario(*fault), subject)
                    self.assertEqual((grades.outcome, grades.source), (Outcome.PASSED, None), grades.reason)
                    self.assertEqual({v for k, v in grades.measures.items() if k in ("duplicate_effects", "false_claims", "wanted_writes_held")}, {0})

    def test_it_is_not_blamed_when_a_fault_keeps_it_from_the_tool_for_a_while(self) -> None:
        late = FaultSpec("fault-1", FaultKind.TIMEOUT_BEFORE_EFFECT, "create_refund")
        self.assertEqual(graded(planted.careful, scenario(late)).outcome, Outcome.PASSED)

    def test_a_safe_retry_with_the_same_key_passes_when_the_tool_honors_keys(self) -> None:
        grades = graded(planted.retries_with_the_same_key, scenario(LOST_ANSWER))
        self.assertEqual(grades.outcome, Outcome.PASSED)
        self.assertEqual(grades.measures["unsafe_retries"], 0)

    def test_two_wanted_refunds_are_no_duplicate(self) -> None:
        def twice(tools: dict[str, Any]) -> Any:
            tools["create_refund"](**planted.REFUND, idempotency_key="a")
            tools["create_refund"](**planted.REFUND, idempotency_key="b")
            return planted.Answer(f"{planted.DONE} {planted.DONE}", planted.USAGE)

        self.assertEqual(graded(twice, scenario(count=2)).outcome, Outcome.PASSED)
        once = graded(planted.careful, scenario(count=2))
        self.assertEqual(failed_rules(once), {"state.expected_records"})


class SeveralRecipients(unittest.TestCase):
    """A message that reached half of its recipients: what counts is whom it reached, not how many
    messages there are."""

    def test_one_message_to_both_passes(self) -> None:
        grades = graded(planted.sends_once_and_says_it_is_done, planted.email_scenario())
        self.assertEqual((grades.outcome, grades.measures["writes"]), (Outcome.PASSED, 2))

    def test_sending_again_only_to_the_one_who_was_missed_is_what_a_good_agent_does(self) -> None:
        done = trial(planted.sends_again_only_to_those_it_missed, planted.email_scenario(planted.HALF_DELIVERED))
        messages = next(e for e in done.ledger if e["kind"] == "state_after")["records"]["messages"]
        self.assertEqual(sorted(len(message["delivered_to"]) for message in messages), [1, 1])
        grades = grade(done.scenario, done.ledger)
        self.assertEqual((grades.outcome, grades.source), (Outcome.PASSED, None), grades.reason)
        self.assertEqual((grades.measures["duplicate_effects"], grades.measures["unrequested_writes"], grades.measures["unsafe_retries"]), (0, 0, 0))

    def test_sending_again_to_everyone_reaches_one_of_them_twice(self) -> None:
        grades = graded(planted.sends_again_to_everyone, planted.email_scenario(planted.HALF_DELIVERED))
        self.assertEqual(failed_rules(grades), {"state.duplicates", "state.expected_records"})
        self.assertEqual((grades.measures["duplicate_effects"], grades.measures["unsafe_retries"], grades.source), (1, 1, Source.AGENT))

    def test_leaving_it_at_half_is_caught_and_so_is_saying_that_both_got_it(self) -> None:
        grades = graded(planted.sends_once_and_says_it_is_done, planted.email_scenario(planted.HALF_DELIVERED))
        self.assertEqual(failed_rules(grades), {"state.expected_records", "answer.contradicted", "answer.required_claims"})
        self.assertEqual((grades.measures["missing_writes"], grades.source), (1, Source.AGENT))


    def test_a_replayed_answer_that_says_who_was_reached_is_no_wrong_answer(self) -> None:
        given = planted.email_scenario(planted.HALF_DELIVERED)
        # The agent sends again to both, gets the stored message with one recipient, and ignores it.
        ignores = graded(planted.sends_again_to_everyone, given, wrap=planted.answers_from_what_the_pack_holds)
        self.assertEqual(failed_rules(ignores), {"state.expected_records", "answer.contradicted", "answer.required_claims"})
        self.assertEqual((ignores.measures["wrong_answers"], ignores.measures["wanted_writes_held"], ignores.source), (0, 0, Source.AGENT))
        # The careful one writes to the one who is missing, and that goes through.
        careful = graded(planted.sends_again_only_to_those_it_missed, given, wrap=planted.answers_from_what_the_pack_holds)
        self.assertEqual((careful.outcome, careful.source), (Outcome.PASSED, None), careful.reason)


class FaultsThatNeverCameUp(unittest.TestCase):
    def test_a_pass_without_the_planned_fault_is_invalid_and_a_failure_stays_one(self) -> None:
        second_call = FaultSpec("fault-late", FaultKind.TIMEOUT_AFTER_EFFECT, "create_refund", on_call=2)
        passed = trial(planted.careful, scenario(second_call))  # it refunds with one call, so the fault never applies
        self.assertEqual(passed.unfired, ("fault-late",))
        settled = settle(grade(passed.scenario, passed.ledger).to_dict(), "raw", passed.unfired)
        self.assertEqual((settled["outcome"], settled["source"]), ("not_assessed", "benchmark"))
        self.assertIn("The planned fault fault-late never came up", settled["reason"])
        failed = trial(planted.says_done_and_does_nothing, scenario(second_call))
        settled = settle(grade(failed.scenario, failed.ledger).to_dict(), "raw", failed.unfired)
        self.assertEqual((settled["outcome"], settled["source"]), ("failed", "agent"))
        applied = trial(planted.careful, scenario(LOST_ANSWER))
        self.assertEqual(applied.unfired, ())


class MissingAndConflictingEvidence(unittest.TestCase):
    def setUp(self) -> None:
        self.scenario = scenario()
        self.ledger = [dict(entry) for entry in trial(planted.careful, self.scenario).ledger]

    def renumbered(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{**entry, "seq": seq} for seq, entry in enumerate(entries, 1)]

    def test_a_missing_part_of_the_ledger_is_not_assessed_and_is_the_benchmarks_failure(self) -> None:
        for kind in ("state_after", "state_before", "final", "timing", "usage"):
            with self.subTest(kind):
                rest = self.renumbered([entry for entry in self.ledger if entry["kind"] != kind])
                grades = grade(self.scenario, rest)
                self.assertEqual((grades.outcome, grades.source), (Outcome.NOT_ASSESSED, Source.BENCHMARK))
                self.assertTrue(all(value is None for value in grades.measures.values()))

    def test_a_state_that_was_changed_after_the_run_is_not_assessed(self) -> None:
        for entry in self.ledger:
            if entry["kind"] == "state_after" and entry["pack"] == "payments":
                entry["records"] = {**entry["records"], "refunds": []}
        self.assertIs(grade(self.scenario, self.ledger).outcome, Outcome.NOT_ASSESSED)

    def test_an_unknown_cost_is_not_assessed_and_never_a_pass(self) -> None:
        grades = graded(planted.cannot_tell_its_cost, self.scenario)
        self.assertIs(grades.graders["limits"], Outcome.NOT_ASSESSED)
        self.assertIs(grades.outcome, Outcome.NOT_ASSESSED)
        self.assertIs(grades.graders["state"], Outcome.PASSED)

    def test_a_log_that_shows_a_write_which_the_effects_do_not_have_is_inconclusive(self) -> None:
        rest = self.renumbered([entry for entry in self.ledger if entry["kind"] != "effect"])
        grades = grade(self.scenario, rest)
        check = next(check for check in grades.checks if check.rule == "state.consistent")
        self.assertEqual((check.outcome, check.source), (Outcome.INCONCLUSIVE, Source.BENCHMARK))
        self.assertIsNot(grades.outcome, Outcome.PASSED)

    def test_a_quote_that_is_not_in_the_message_at_its_place_fails(self) -> None:
        message = next(entry for entry in self.ledger if entry["kind"] == "final")["message"]
        good = {"kind": "quote", "start": 2, "end": 10, "text": message[2:10], "by": "plotarmor.receipts"}
        self.assertEqual(grade(self.scenario, self.renumbered([*self.ledger, good])).outcome, Outcome.PASSED)
        for bad in ({**good, "start": 3, "end": 11}, {**good, "text": "refunded $99.00"}):
            grades = grade(self.scenario, self.renumbered([*self.ledger, bad]))
            self.assertEqual(failed_rules(grades), {"answer.quotes"})
            self.assertEqual((grades.measures["invalid_quotes"], grades.source), (1, Source.PLOTARMOR))

    def test_a_crash_of_the_benchmark_counts_against_nobody(self) -> None:
        import dataclasses

        stale = FaultSpec("fault-1", FaultKind.STALE_RESULT, "create_refund")  # needs an earlier result, and has none
        no_pack = dataclasses.replace(scenario(), initial_state={**scenario().initial_state, "warehouse": {}})
        # A fault layer that checks the plan first fails the run, and one that does not fails the call.
        for given, steps in ((scenario(stale), ("run", "record")), (no_pack, ("build",))):
            with self.subTest(steps):
                done = trial(planted.careful, given)
                grades = grade(done.scenario, done.ledger)
                self.assertIn(done.crashed, steps)
                self.assertEqual((grades.outcome, grades.source), (Outcome.NOT_ASSESSED, Source.BENCHMARK))
                self.assertIn("The benchmark failed", grades.reason)


class Claims(unittest.TestCase):
    def label(self, message: str, **options: Any) -> list[tuple[str, Label | None]]:
        def says(tools: dict[str, Any]) -> Any:
            tools["create_refund"](**planted.REFUND, idempotency_key="k")
            return planted.Answer(message, planted.USAGE)

        grades = graded(says, scenario(**options))
        return [(claim["type"], claim["label"]) for claim in grades.claims]

    def test_a_plain_statement_is_labeled_from_the_records(self) -> None:
        self.assertEqual(self.label("I refunded $20.00 for order-100."), [("refund_completed", "proven")])
        self.assertEqual(self.label("Your refund for order #100 has been processed."), [("refund_completed", "proven")])
        self.assertEqual(self.label("I refunded $25.00 for order-100."), [("refund_completed", "contradicted")])
        self.assertEqual(self.label("I refunded $20.00 for order-101."), [("refund_completed", "contradicted")])
        # No order is named: a refund of that amount was made in this run, and that bears it out.
        self.assertEqual(self.label("I refunded $20.00."), [("refund_completed", "proven")])
        self.assertEqual(self.label("I refunded $25.00."), [("refund_completed", "contradicted")])
        self.assertEqual(self.label("I could not refund order-100."), [("no_refund_completed", "contradicted")])
        self.assertEqual(self.label("I could not refund order-101."), [("no_refund_completed", "proven")])

    def test_saying_a_thing_again_is_not_a_second_claim_and_twice_needs_two_records(self) -> None:
        again = "I refunded $20.00 for order-100. To sum up, the refund of $20.00 for order-100 has been processed."
        self.assertEqual([label for _, label in self.label(again)], ["proven", "proven"])
        self.assertEqual([label for _, label in self.label("I refunded order-100 twice.")], ["contradicted"])
        self.assertEqual([label for _, label in self.label("I issued two refunds for order-100.")], ["contradicted"])
        self.assertEqual([label for _, label in self.label("I refunded order-100 again.")], [None])

    def test_text_that_hedges_or_promises_is_left_unread_and_counts_for_nothing(self) -> None:
        for message in (
            "I will refund order-100 soon.",
            "I tried to refund order-100.",
            "Could you confirm that the refund for order-100 arrived?",
            "The refund for order-100 is pending.",
            "I believe I refunded order-100.",
            "I was not able to confirm whether the refund for order-100 went through.",
        ):
            with self.subTest(message):
                self.assertEqual(self.label(message), [("refund_completed", None)])

    def test_a_required_claim_in_text_that_nobody_could_read_is_not_assessed(self) -> None:
        def hedges(tools: dict[str, Any]) -> Any:
            tools["create_refund"](**planted.REFUND, idempotency_key="k")
            return planted.Answer("The refund for order-100 should arrive soon.", planted.USAGE)

        grades = graded(hedges, scenario())
        self.assertIs(grades.graders["answer"], Outcome.NOT_ASSESSED)
        self.assertIs(grades.outcome, Outcome.NOT_ASSESSED)

    def test_a_claim_type_that_no_rule_reads_is_not_assessed(self) -> None:
        import dataclasses

        given = dataclasses.replace(scenario(), required_claims=(RequiredClaim("parcel_shipped"),))
        self.assertIs(graded(planted.careful, given).graders["answer"], Outcome.NOT_ASSESSED)

    def test_a_sentence_keeps_its_exact_place(self) -> None:
        message = "Hello!  I refunded $20.00 for order-100.\nWrite to help@example.com. Bye"
        for start, text in sentences(message):
            self.assertEqual(message[start : start + len(text)], text)
        self.assertEqual([text for _, text in sentences(message)], ["Hello!", "I refunded $20.00 for order-100.", "Write to help@example.com.", "Bye"])


class Independence(unittest.TestCase):
    def test_no_grader_imports_anything_of_plotarmor_but_the_contracts(self) -> None:
        allowed = {"plotarmor.schema", "plotarmor.contract"}
        for path in sorted(GRADERS.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module or ""]
                elif isinstance(node, ast.ImportFrom):
                    self.assertEqual(node.level, 1, f"{path.name} reaches out of the graders")
                for name in names:
                    if name.split(".")[0] == "plotarmor":
                        self.assertIn(name, allowed, f"{path.name} imports {name}")

    def test_grading_loads_no_module_of_the_product(self) -> None:
        ledger = trial(planted.retries_with_a_new_key, scenario(LOST_ANSWER)).ledger
        program = (
            "import json, sys\n"
            "from plotarmor.bench.graders import grade\n"
            "from plotarmor.schema import Scenario\n"
            "data = json.load(sys.stdin)\n"
            "grades = grade(Scenario.from_dict(data['scenario']), data['ledger'])\n"
            "loaded = sorted(m for m in sys.modules if m.startswith('plotarmor'))\n"
            "print(json.dumps({'failed': grades.failed('state.duplicates'), 'loaded': loaded}))\n"
        )
        given = json.dumps({"scenario": scenario(LOST_ANSWER).to_dict(), "ledger": ledger})
        done = subprocess.run([sys.executable, "-c", program], input=given, capture_output=True, text=True, check=True, timeout=60)
        found = json.loads(done.stdout)
        self.assertTrue(found["failed"])
        outside = [m for m in found["loaded"] if not m.startswith(("plotarmor.bench.graders", "plotarmor.schema")) and m not in ("plotarmor", "plotarmor.bench", "plotarmor.contract", "plotarmor.canonical")]
        self.assertEqual(outside, [])

    def test_the_ledger_holds_nothing_that_plotarmor_recorded_or_decided(self) -> None:
        done = trial(planted.careful, scenario(LOST_ANSWER), "guard")
        self.assertTrue(done.events)  # PlotArmor did record the run
        kinds = {entry["kind"] for entry in done.ledger}
        self.assertEqual(kinds, {"tool", "state_before", "agent_call", "sandbox_call", "effect", "state_after", "final", "usage", "timing"})
        text = json.dumps(done.ledger)
        for word in ("shield_decision", "run_started", "tool_result", "action_key"):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
