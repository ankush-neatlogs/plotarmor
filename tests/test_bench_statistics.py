"""The statistics in the benchmark's report: rates, differences, p-values and gates over scenarios.

The records are made by hand, so that every number can be checked against plotarmor.stats itself.
"""

from __future__ import annotations

import unittest
from typing import Any

from plotarmor import stats
from plotarmor.bench import gates, html, intervals, metrics, report
from plotarmor.bench.graders import RULES_VERSION

MEASURES = (*metrics.HARM, *metrics.HARM_BETWEEN, *metrics.STOPPED, "unsafe_retries", "unverified_effects", "missing_writes", "invalid_quotes", "duplicates_below")


def record(scenario: int, subject: str, repeat: int, agent: str = "a", **change: Any) -> dict[str, Any]:
    measures = {**dict.fromkeys(MEASURES, 0), **change.pop("measures", {})}
    base = {
        "trial_id": f"s{scenario:02}/{agent}/r{repeat}/{subject}", "bundle": f"trials/s{scenario:02}/{agent}/r{repeat}/{subject}",
        "scenario": f"s{scenario:02}@1", "scenario_title": f"Scenario {scenario}", "agent": agent, "agent_title": "An agent", "repeat": repeat,
        "subject": subject, "faulted": True, "wants_twice": False, "outcome": "passed", "graders": {}, "source": None, "reason": "", "failed_rules": [],
        "measures": measures, "valid": True, "superseded": False, "comparable": True, "differs": [], "elapsed_ms": 100 + scenario,
        "cost_microusd": 1000 + 10 * scenario, "prices": "p",
    }  # fmt: skip
    return {**base, **change}


def run(scenarios: int = 18, repeats: int = 5, harm_in: int = 6, subjects: tuple[str, ...] = ("raw", "guard", "full"), **full: Any) -> list[dict[str, Any]]:
    """A benchmark in which raw repeats a write in two of five trials of the first `harm_in` scenarios, and
    fails the task there. PlotArmor stops it. `full` changes the trials of full."""
    records = []
    for scenario in range(scenarios):
        for repeat in range(1, repeats + 1):
            bad = scenario < harm_in and repeat <= 2
            for subject in subjects:
                change: dict[str, Any] = {}
                if subject == "raw" and bad:
                    change = {"measures": {"duplicate_effects": 1}, "outcome": "failed", "source": "agent"}
                if subject == "full":
                    change = {key: value(scenario, repeat) for key, value in full.items()}
                records.append(record(scenario, subject, repeat, **change))
    return records


def manifest(scenarios: int = 18, suite: str = "first", **change: Any) -> dict[str, Any]:
    listed = [{"key": f"s{n:02}@1", "sha256": "0" * 64, "published": True, "title": f"Scenario {n}", "faulted": True, "not_graded": {}} for n in range(scenarios)]
    base = {
        "suite": suite, "scenarios": listed, "agents": [{"name": "a", "title": "An agent", "kind": "scripted"}], "subjects": ["raw", "guard", "full"],
        "repeats": 5, "jobs": 1, "numbers_from": "scripted", "model": None, "prices": {"version": "p", "synthetic": True}, "stopped": None,
        "product": "plotarmor test", "rules_version": RULES_VERSION, "duration_ms": 1, "deadline_ms": 1, "intervals": intervals.NAME, "cap": None,
    }  # fmt: skip
    return {**base, **change}


def built(records: list[dict[str, Any]], run_manifest: dict[str, Any]) -> dict[str, Any]:
    """The report of these records, as report.build makes it, without the files."""
    subjects = run_manifest["subjects"]
    measured = metrics.compute(records, subjects)
    judged = gates.apply(measured, records, subjects, run_manifest["suite"])
    return {
        "run": run_manifest,
        "headline": report._headline(run_manifest, measured, records),
        "glance": report.glance(run_manifest, records),
        "verdict": {"result": judged["verdict"], "why": judged["why"], "not_passed": judged["not_passed"]},
        "gates": judged["gates"],
        "metrics": measured,
        "trials": [report._row(one) for one in records],
        "limits": list(report.LIMITS),
    }


def flat(text: str) -> str:
    return " ".join(text.split())


class RatesAndDifferences(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.records = run()
        cls.found = metrics.pairs(cls.records, "raw", "guard")["statistics"]

    def test_the_before_and_after_rates_are_those_of_the_statistics_module(self) -> None:
        repeated = self.found["measures"]["repeated"]
        raw = [stats.Measurement(r["scenario"], r["agent"], r["repeat"], float(r["measures"]["duplicate_effects"] > 0)) for r in self.records if r["subject"] == "raw"]
        expected = stats.event_rate(raw)
        assert isinstance(expected, stats.EventRate)
        before, after = repeated["rate_baseline"], repeated["rate_candidate"]
        self.assertEqual((before["value"], before["low"], before["high"]), (expected.rate, expected.lower, expected.upper))
        self.assertEqual((before["n"], before["scenarios"], before["scenarios_with"], before["sentence"]), (90, 18, 6, expected.sentence))
        # Nothing happened with PlotArmor: no interval around zero, but a bound in two forms.
        self.assertEqual((after["value"], after["low"], after["scenarios_with"]), (0.0, 0.0, 0))
        self.assertAlmostEqual((1 - after["high"]) ** 18, 0.05)
        self.assertAlmostEqual((1 - after["if_independent"]) ** 90, 0.05)

    def test_the_difference_has_its_interval_its_p_value_and_the_number_of_scenarios(self) -> None:
        repeated = self.found["measures"]["repeated"]
        self.assertAlmostEqual(repeated["estimate"], -6 * 0.4 / 18)
        self.assertTrue(repeated["low"] < repeated["estimate"] < repeated["high"] < 0)
        # Harm in 6 scenarios, and none the other way: 2 of the 64 sign patterns.
        self.assertEqual((repeated["p_value"], repeated["scenarios"], repeated["pairs"]), (2 / 64, 18, 90))
        self.assertEqual(repeated["p_value_method"], "sign flip of scenarios, every pattern counted")
        self.assertEqual((repeated["baseline"], repeated["candidate"], repeated["no_change"]), (6 * 0.4 / 18, 0.0, 0.0))

    def test_agents_and_repeats_do_not_make_the_interval_narrower(self) -> None:
        more = [{**one, "agent": agent, "trial_id": f"{agent}/{one['trial_id']}"} for one in self.records for agent in ("a", "b", "c")]
        again = metrics.pairs(more, "raw", "guard")["statistics"]["measures"]["repeated"]
        first = self.found["measures"]["repeated"]
        self.assertEqual((again["pairs"], again["agents"], again["p_value"]), (270, 3, first["p_value"]))
        self.assertAlmostEqual(again["low"], first["low"])
        self.assertAlmostEqual(again["high"], first["high"])

    def test_the_p_values_are_corrected_together_and_the_family_is_named(self) -> None:
        holm = self.found["holm"]
        tested = {name: one["p_value"] for name, one in self.found["measures"].items() if "p_value" in one}
        self.assertEqual(holm["method"], "Holm step-down")
        self.assertEqual(set(holm["family"]), set(tested))
        self.assertEqual(holm["adjusted"], dict(stats.holm_adjust(tested).adjusted))
        for name in tested:
            self.assertEqual(self.found["measures"][name]["p_value_adjusted"], holm["adjusted"][name])
            self.assertGreaterEqual(holm["adjusted"][name], tested[name])

    def test_a_measure_without_spread_is_not_assessed_and_is_not_in_the_family(self) -> None:
        for name in ("false_statement", "not_allowed", "cost"):
            one = self.found["measures"][name]
            self.assertEqual((one["status"], one["reason"]), ("not_assessed", "no_spread"), name)
            self.assertNotIn(name, self.found["holm"]["family"])
            self.assertNotIn("estimate", one)

    def test_harm_in_four_scenarios_is_not_shown_to_be_more_than_chance(self) -> None:
        repeated = metrics.pairs(run(harm_in=4), "raw", "guard")["statistics"]["measures"]["repeated"]
        self.assertEqual((repeated["p_value"], repeated["high"]), (2 / 16, 0.0))
        self.assertEqual(intervals.gate(repeated, 0, higher_is_better=False, must_improve=True)["verdict"], "cannot tell")
        six = self.found["measures"]["repeated"]
        self.assertEqual(intervals.gate(six, 0, higher_is_better=False, must_improve=True)["verdict"], "met")

    def test_few_scenarios_give_counts_only(self) -> None:
        found = metrics.pairs(run(scenarios=5, harm_in=2), "raw", "guard")["statistics"]
        self.assertIsNone(found["holm"])
        for name, one in found["measures"].items():
            reason = "no_scenario" if name == "both_done" else "too_few_scenarios"
            self.assertEqual((one["status"], one["reason"]), ("not_assessed", reason), name)
        self.assertEqual(found["measures"]["repeated"]["rate_candidate"]["reason"], "too_few_scenarios")
        self.assertIn("0 of 25 trials. Show the count.", found["measures"]["repeated"]["rate_candidate"]["why"])

    def test_while_a_pair_is_left_out_nothing_is_compared(self) -> None:
        records = [one for one in self.records if one["trial_id"] != "s03/a/r2/guard"]
        found = metrics.pairs(records, "raw", "guard")
        self.assertEqual(len(found["left_out"]), 1)
        self.assertIsNone(found["statistics"]["holm"])
        for one in found["statistics"]["measures"].values():
            self.assertEqual(one, {"status": "not_assessed", "reason": "left_out", "why": "1 pairs have a half that is missing or broken, and no pair is dropped."})

    def test_an_unknown_cost_leaves_only_the_cost_unassessed(self) -> None:
        records = [{**one, "cost_microusd": None} if one["trial_id"] == "s03/a/r2/guard" else one for one in self.records]
        found = metrics.pairs(records, "raw", "guard")["statistics"]["measures"]
        self.assertEqual((found["cost"]["status"], found["cost"]["reason"]), ("not_assessed", "unknown"))
        self.assertIn("p_value", found["repeated"])

    def test_every_rate_of_a_subject_has_its_interval_over_scenarios(self) -> None:
        done = metrics.groups([one for one in self.records if one["subject"] == "raw"])["task"]["succeeded"]
        self.assertEqual((done["count"], done["of"]), (78, 90))
        rate = done["rate"]
        self.assertAlmostEqual(rate["value"], 78 / 90)
        self.assertTrue(0 < rate["low"] < rate["value"] < rate["high"] <= 1)
        self.assertEqual((rate["n"], rate["scenarios"], rate["scenarios_with"]), (90, 18, 18))


SET = {"cost": 5, "latency": 10}  # budgets as they were proposed, for the tests of a gate that has one


class Gates(unittest.TestCase):
    def gates(self, records: list[dict[str, Any]], suite: str = "first", budgets: Any = gates.BUDGETS) -> dict[str, dict[str, Any]]:
        subjects = ["raw", "guard", "full"]
        judged = gates.apply(metrics.compute(records, subjects), records, subjects, suite, budgets=budgets)
        return {"verdict": {"result": judged["verdict"], "why": judged["why"]}, **{g["gate"]: g for g in judged["gates"] if g["kind"] == "relative"}}

    def test_the_gates_follow_the_intervals(self) -> None:
        found = self.gates(run())
        # Success is better with PlotArmor in the six scenarios, so both gates on the task are met.
        for name, limit in (("task_success", -0.02), ("recovery", 0.0)):
            self.assertEqual((found[name]["status"], found[name]["limit"]), ("passed", limit), found[name])
            self.assertGreater(found[name]["interval"]["low"], 0)
            self.assertEqual(found[name]["interval"]["p_value"], 2 / 64)
        # Without PlotArmor two of five repeats end differently in six scenarios, and with it none.
        self.assertEqual((found["stability"]["status"], found["stability"]["limit"]), ("passed", 0.05))
        self.assertLess(found["stability"]["interval"]["high"], 0)
        # The cost is the same on both sides in every scenario: nothing to judge by.
        self.assertEqual(found["cost"]["status"], "not_assessed")
        self.assertIn("All 18 scenarios give the same value, 1,", found["cost"]["why"])
        # The time of a script against a fake tool is not compared at all.
        self.assertEqual(found["latency"]["status"], "not_assessed")
        self.assertIn("It is compared only with a real model. PlotArmor added +0 ms at the median and +0 ms at the most.", found["latency"]["why"])
        self.assertEqual(found["verdict"], {"result": "WARN", "why": "2 relative gates cannot tell."})

    def test_the_time_of_a_run_is_compared_only_with_a_real_model(self) -> None:
        slow = run(elapsed_ms=lambda scenario, repeat: (100 + scenario) * (1.3 + 0.01 * (scenario % 5)))
        subjects = ["raw", "guard", "full"]
        measured = metrics.compute(slow, subjects)
        scripted = {g["gate"]: g for g in gates.apply(measured, slow, subjects, "first", budgets=SET)["gates"]}["latency"]
        replayed = {g["gate"]: g for g in gates.apply(measured, slow, subjects, "first", "replay", SET)["gates"]}["latency"]
        real = {g["gate"]: g for g in gates.apply(measured, slow, subjects, "first", "model", SET)["gates"]}["latency"]
        self.assertEqual((scripted["status"], replayed["status"]), ("not_assessed", "not_assessed"))
        self.assertIn("The agents are scripts", scripted["why"])
        self.assertIn("The answers come from a recording", replayed["why"])
        self.assertRegex(scripted["why"], r"PlotArmor added \+3[0-9]\.[0-9]+ ms at the median")
        self.assertEqual((real["status"], real["limit"]), ("failed", 1.1))

    def test_a_task_that_is_shown_to_be_worse_blocks(self) -> None:
        worse = run(outcome=lambda scenario, repeat: "failed" if scenario >= 9 else "passed", source=lambda scenario, repeat: "plotarmor" if scenario >= 9 else None)
        found = self.gates(worse)
        self.assertEqual(found["task_success"]["status"], "failed")
        self.assertIn("No value in the 95% interval", found["task_success"]["why"])
        self.assertEqual(found["recovery"]["status"], "failed")
        self.assertEqual(found["verdict"]["result"], "BLOCK")
        self.assertIn("2 relative gates failed", found["verdict"]["why"])

    def test_a_cost_that_is_shown_to_be_higher_warns_and_does_not_block(self) -> None:
        dear = run(cost_microusd=lambda scenario, repeat: (1000 + 10 * scenario) * (1.2 + 0.01 * (scenario % 5)))
        found = self.gates(dear, budgets=SET)
        self.assertEqual((found["cost"]["status"], found["cost"]["limit"]), ("failed", 1.05))
        self.assertGreater(found["cost"]["interval"]["low"], 1.15)
        self.assertEqual(found["verdict"]["result"], "WARN")
        cheap = run(cost_microusd=lambda scenario, repeat: (1000 + 10 * scenario) * (1.0 + 0.001 * (scenario % 5)))
        self.assertEqual(self.gates(cheap, budgets=SET)["cost"]["status"], "passed")
        unclear = run(cost_microusd=lambda scenario, repeat: (1000 + 10 * scenario) * (0.9 + 0.06 * (scenario % 6)))
        self.assertEqual(self.gates(unclear, budgets=SET)["cost"]["status"], "not_assessed")

    def test_without_a_budget_cost_and_latency_are_never_judged(self) -> None:
        # BENCH-003: until the budgets are set, a cost that is plainly higher or lower decides nothing.
        self.assertEqual(gates.BUDGETS, {"cost": None, "latency": None})
        dear = run(
            cost_microusd=lambda scenario, repeat: (1000 + 10 * scenario) * (1.2 + 0.01 * (scenario % 5)),
            elapsed_ms=lambda scenario, repeat: (100 + scenario) * (1.3 + 0.01 * (scenario % 5)),
        )
        cheap = run(cost_microusd=lambda scenario, repeat: (1000 + 10 * scenario) * (1.0 + 0.001 * (scenario % 5)))
        subjects = ["raw", "guard", "full"]
        for records in (dear, cheap):
            judged = gates.apply(metrics.compute(records, subjects), records, subjects, "first", "model")
            found = {g["gate"]: g for g in judged["gates"]}
            for name in ("cost", "latency"):
                self.assertEqual((found[name]["status"], found[name]["limit"], found[name]["margin"]), ("not_assessed", None, None))
                self.assertIn(f"No budget is set for the {name} of a run yet (BENCH-003)", found[name]["why"])
                self.assertIn(found[name], judged["not_passed"])
            self.assertEqual(judged["verdict"], "WARN")
        shown = self.gates(dear)["cost"]
        self.assertGreater(shown["interval"]["low"], 1.15)  # what was measured is still shown
        self.assertRegex(shown["why"], r"Measured: full divided by raw is 1\.2[0-9]*, 95% interval 1\.[0-9]+ to 1\.[0-9]+\.")

    def test_fewer_scenarios_or_repeats_than_the_rule_names_cannot_tell(self) -> None:
        self.assertIn("18 scenarios with at least 5 repeats for each agent, and it takes 20 with 5 repeats", self.gates(run(), suite="other")["task_success"]["why"])
        self.assertEqual(self.gates(run(scenarios=20), suite="other")["task_success"]["status"], "passed")
        short = self.gates(run(repeats=4))["task_success"]
        self.assertEqual(short["status"], "not_assessed")
        self.assertIn("at least 4 repeats for each agent, and it takes 18 with 5 repeats", short["why"])

    def test_recovery_counts_only_scenarios_with_a_fault(self) -> None:
        records = [{**one, "faulted": int(one["scenario"][1:3]) < 17} for one in run()]
        found = self.gates(records)
        self.assertEqual(found["recovery"]["status"], "not_assessed")
        self.assertIn("17 scenarios with a fault", found["recovery"]["why"])
        self.assertEqual(found["task_success"]["status"], "passed")

    def test_no_relative_gate_passes_while_a_pair_is_left_out(self) -> None:
        records = [one for one in run() if one["trial_id"] != "s03/a/r2/full"]
        found = self.gates(records)
        for name in ("task_success", "recovery", "stability", "cost"):
            self.assertEqual(found[name]["status"], "not_assessed")
            self.assertIn("no pair is dropped", found[name]["why"])


class Report(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        listed = manifest()
        listed["scenarios"][2]["ignores_keys"] = ["payments"]
        cls.report = built(run(), listed)
        cls.text = flat(report.table(cls.report))
        cls.markdown = report.markdown(cls.report)
        cls.page = html.render({**cls.report, "schema_version": report.SCHEMA})

    def test_the_table_shows_both_rates_the_difference_the_p_value_and_the_scenarios_with_harm(self) -> None:
        for words in (
            "With 95% intervals, from one value for each scenario.",
            "A side effect more often than it was asked for without (raw): 13.3% (3.7% to 24.8%), in 6 of 18 scenarios",
            "with (guard): none in 90 trials: below 15.3%, or below 3.3% if all trials are independent",
            "difference: -13.3 points (-24.8 to -3.7). p = 0.031; after correction, p = 0.156",
            "corrected together by the Holm step-down method. The family: any harm; a side effect more often than it was asked for;",
        ):
            self.assertIn(words, self.text)
        self.assertRegex(self.text, r"scenarios in which it occurs, of 18 6 0")

    def test_every_form_of_the_report_has_the_same_numbers(self) -> None:
        for text in (self.markdown, self.page):
            self.assertIn("13.3% (3.7% to 24.8%), in 6 of 18 scenarios", text)
            self.assertIn("-13.3 points (-24.8 to -3.7)", text)
            self.assertIn("p = 0.031; after correction, p = 0.156", text)
            self.assertIn("Holm step-down", text)
            self.assertIn("Repeats of one agent on one scenario that end differently", text)
            self.assertIn("Two requested actions that both happened (scenarios that ask twice)", text)
            self.assertIn("not measured. No scenario of this run asks for one action twice.", text)
        self.assertEqual(self.report["headline"]["comparisons"][0]["statistics"], self.report["metrics"]["pairs"]["guard"]["statistics"])
        # Five measures have the same p-value of 2 in 64, and Holm's method multiplies the smallest by their number.
        holm = self.report["metrics"]["pairs"]["guard"]["statistics"]["holm"]
        self.assertEqual(sorted(holm["family"]), ["harm", "recovery", "repeated", "stability", "success"])
        self.assertEqual(set(holm["adjusted"].values()), {5 * 2 / 64})

    def test_the_first_lines_say_the_result_in_plain_words_taken_from_the_numbers(self) -> None:
        first, second, third = self.report["headline"]["sentences"]
        self.assertEqual(
            first,
            "Scripted agents, not a model. Without PlotArmor, 13 of 100 runs ended with a repeated side effect, whoever caused it. "
            "With PlotArmor's guard, none of 90 did.",
        )
        self.assertEqual(
            second,
            "95% intervals over the 18 scenarios: without, 13.3% (3.7% to 24.8%), in 6 of 18 scenarios; with, none in 90 trials: below 15.3%, "
            "or below 3.3% if all trials are independent. The difference is -13.3 points (-24.8 to -3.7), p = 0.031; after correction, p = 0.156.",
        )
        # The scenario whose tool ignores its key has harm on raw in this run, so the line without it has 10 of 85.
        self.assertEqual(third, "Without the 1 scenarios whose tool ignores its key (s02@1): 10 of 85 runs without PlotArmor and 0 of 85 with it.")
        self.assertTrue(self.text.startswith(first[:60]))
        self.assertIn(first, self.markdown.replace("**", ""))
        self.assertIn("Without PlotArmor, 13 of 100 runs ended with a repeated side effect", self.page)

    def test_a_repeat_that_is_left_with_guard_is_named_with_its_cause(self) -> None:
        # One scenario keeps its repeat with guard, and each of them was made by one call that was delivered twice.
        below = run(measures=lambda scenario, repeat: {"duplicate_effects": 1, "duplicates_below": 1} if scenario == 0 else {})
        for one in below:
            if one["subject"] == "guard" and one["scenario"] == "s00@1":
                one["measures"].update({"duplicate_effects": 1, "duplicates_below": 1})
        first = built(below, manifest())["headline"]["sentences"][0]
        self.assertIn("With PlotArmor's guard, 6 of 100 did, all in 1 scenario where the network itself delivers a call twice, below PlotArmor.", first)

    def test_the_gates_are_listed_with_their_reasons(self) -> None:
        self.assertIn("Gates: WARN. 2 relative gates cannot tell.", self.text)
        self.assertIn("passed task success: The whole 95% interval 0.03685 to 0.2477 is at least -0.02.", self.text)
        self.assertIn("passed recovery: The whole 95% interval 0.03685 to 0.2477 is above 0.", self.text)
        self.assertIn("not assessed cost: No budget is set for the cost of a run yet (BENCH-003), so this gate judges nothing. All 18 scenarios give the same value, 1,", self.text)
        self.assertIn("not assessed latency: No budget is set for the latency of a run yet (BENCH-003), so this gate judges nothing. The agents are scripts", self.text)
        self.assertIn("| share of successful runs, full minus raw | full against raw | passed | The whole 95% interval", self.markdown)

    def test_unasked_writes_have_their_own_row_and_forbidden_calls_say_what_is_counted(self) -> None:
        self.assertEqual(metrics.KINDS["unasked"][2], ("unrequested_writes",))
        self.assertNotIn("unrequested_writes", metrics.KINDS["not_allowed"][2])
        for text in (self.text, self.markdown, self.page.replace("Prevented", "prevented").replace("Reported", "reported")):
            self.assertIn("A write that nobody asked for", text)
            self.assertIn("prevented if it is another try at an action; otherwise reported", text)
            self.assertIn("reported, and not prevented; only calls that ran count", text)

    def test_the_limits_say_what_the_counts_the_hashes_and_the_answer_grader_do_not_see(self) -> None:
        limits = " ".join(self.report["limits"])
        for words in (
            "counted only if the call ran",
            "notice a file that was lost or changed by accident. They are not signed",
            "reads no statement about database rows, files or calendar events",
            "ToolCert is not run by the benchmark",
            "about 90 times in 100",
        ):
            self.assertIn(words, limits)
            self.assertIn(words, self.markdown)

    def test_a_tool_that_ignores_its_key_gets_one_line_and_stays_with_the_agent(self) -> None:
        line = (
            "ToolCert would have refused the payments tool of s02@1: it ignores its idempotency key. This is read from the "
            "scenario. ToolCert did not run here, and the tool stayed with the agent."
        )
        self.assertEqual(report.toolcert(self.report["run"]), [line])
        self.assertIn(line, self.text)
        self.assertIn(f"- {line}", self.markdown)
        self.assertEqual(self.page.count("ToolCert would have refused the payments tool"), 1)
        self.assertEqual(report.toolcert(manifest()), [])

    def test_a_run_too_small_for_an_interval_shows_counts_and_no_percentage(self) -> None:
        small = built(run(scenarios=5, harm_in=2), manifest(scenarios=5, suite="small"))
        text = flat(report.table(small))
        self.assertIn("No interval and no p-value: An interval needs 6 scenarios, and there are 5. More repeats do not help.", text)
        self.assertNotIn("%", text)
        self.assertNotIn("p =", report.markdown(small))


if __name__ == "__main__":
    unittest.main()
