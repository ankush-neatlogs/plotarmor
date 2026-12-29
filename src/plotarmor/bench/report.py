"""Builds the report of a run from its trial records, and nothing else.

A run directory holds what the run wrote:

    manifest.json    what was run: suite, scenarios with their hashes, agents, subjects, repeats
    environment.json product, Python, hardware class
    runs.jsonl       one record for each trial that was started
    trials/          one bundle for each trial

and what this module builds from those, the same bytes every time:

    metrics.json     the metric groups, by subject, agent and scenario, and the pairs
    failures.jsonl   every trial that did not pass, with its source and reason
    replay/index.json  the command that replays each trial
    report.json      everything that the report shows
    report.md        before and after, as text
    report.html      the same with every scenario and a link to each trial's evidence
"""

from __future__ import annotations

import errno
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from plotarmor.bench import gates, html, intervals, metrics
from plotarmor.bench.bundle import BundleError
from plotarmor.bench.graders import RULES_VERSION, rule_names
from plotarmor.bench.graders.result import Outcome, Source, worst
from plotarmor.contract import MAX_INT
from plotarmor.schema import Grader, Subject

SCHEMA = "plotarmor.bench-report/v1"
SCENARIO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")
OUTCOME_BY_NAME = {outcome.value: outcome for outcome in Outcome}
OUTCOMES = frozenset(OUTCOME_BY_NAME)
OUTCOME_RANK = {
    Outcome.PASSED.value: 0,
    Outcome.NOT_ASSESSED.value: 1,
    Outcome.INCONCLUSIVE.value: 2,
    Outcome.FAILED.value: 3,
}
SOURCES = frozenset(source.value for source in Source)
GRADERS = frozenset(grader.value for grader in Grader)
SUBJECTS = frozenset(subject.value for subject in Subject)
RULES = frozenset(rule_names())
RECORD_FIELDS = (
    "trial_id",
    "bundle",
    "scenario",
    "scenario_title",
    "agent",
    "agent_title",
    "subject",
    "repeat",
    "outcome",
    "graders",
    "source",
    "reason",
    "failed_rules",
    "elapsed_ms",
    "cost_microusd",
    "valid",
    "superseded",
    "comparable",
    "differs",
    "measures",
    "faulted",
    "prices",
)
TEXT_FIELDS = ("trial_id", "bundle", "scenario", "scenario_title", "agent", "agent_title", "subject", "reason")
SUBJECT_TITLES = {
    "raw": "Without PlotArmor",
    "observe": "Observe: recorded only",
    "guard": "Guard: the Shield may stop a repeat",
    "full": "Full: guard, with checks before and after",
}
LIMITS = (
    "A scripted agent is a fixed habit, not a model. Its numbers show what PlotArmor does to that habit, and not how often a real agent has it.",
    "The scenarios were written by the people who build PlotArmor. A suite that somebody else wrote may give other numbers.",
    "The tools are fake systems in memory. Their faults are planted at fixed calls, and real systems fail in more ways.",
    "A count of zero in a few trials does not show that something never happens.",
    "An interval is made from the scenarios, because trials of one scenario resemble each other. It says how a number would vary over other scenarios like these, and the scenarios were chosen by hand.",
    "With rare harm in scenarios that differ very strongly, an interval held the truth about 90 times in 100 in its review, not 95. docs/statistics.md has the numbers.",
    "With scripted agents the trials of a pair are exact repeats. They add no evidence, and the stability gate cannot tell. With a model they are not.",
    "The answer grader reads only plain statements about refunds, charges, emails and tickets. A sentence that it cannot read is not assessed, and is never counted for or against an agent.",
    "The answer grader reads no statement about database rows, files or calendar events. A false statement about one of these is not counted.",
    "A forbidden call and a call past the call limit are counted only if the call ran. A call that was stopped before the tool is in neither count.",
    "The hashes of a bundle notice a file that was lost or changed by accident. They are not signed, so they do not notice somebody who changes a file and its hash together.",
    "ToolCert is not run by the benchmark. Where a scenario's tool ignores its idempotency key, the report says that ToolCert would have refused it, and the tool stays with the agent.",
    "The subject full is the same as guard on the way to a tool. The checks that set it apart are not connected to the benchmark yet.",
    "Time is measured on one laptop with several trials at a time. It shows the order of the cost, not a budget.",
    "The fake tools answer in about a millisecond. The latency gate compares PlotArmor's extra time with almost nothing, so its ratio says little about a real tool.",
)


def expected_graders(not_graded: object) -> frozenset[str]:
    if not isinstance(not_graded, Mapping):
        return frozenset(GRADERS)
    return frozenset(name for name in GRADERS if name not in not_graded or name == Grader.STATE.value)


def missing_graders(graders: Mapping[str, Any], expected: frozenset[str]) -> tuple[str, ...]:
    return tuple(sorted(expected - set(graders)))


def read_records(out: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines() if line]


@dataclass(slots=True)
class _Validation:
    fatal: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    damaged: set[int] = field(default_factory=set)

    def record_problem(self, index: int, message: str) -> None:
        self.problems.append(message)
        self.damaged.add(index)


def build(out: Path) -> dict[str, Any]:
    """Write every derived file of the run in `out` again, and return the report."""
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    records = read_records(out)
    validation = _input_problems(manifest, records)
    if validation.fatal:
        raise BundleError(f"{out} is not a valid benchmark report input: {'; '.join(validation.fatal)}.")
    _damage_records(records, validation)
    subjects = list(manifest["subjects"])
    measured = metrics.compute(records, subjects)
    for agent in manifest["agents"]:
        name = agent["name"]
        measured["by_agent"].setdefault(name, {subject: metrics.groups([]) for subject in subjects})
        if subjects:
            measured["pairs_by_agent"].setdefault(name, {subject: metrics.pairs([], subjects[0], subject) for subject in subjects[1:]})
    judged = gates.apply(measured, records, subjects, manifest["suite"], manifest["numbers_from"])
    if validation.problems:
        judged = _not_assessed(judged, validation.problems)
    failures = [
        {key: record[key] for key in ("trial_id", "bundle", "scenario", "agent", "subject", "repeat", "outcome", "source", "reason", "failed_rules", "superseded")}
        for record in records
        if record["outcome"] != "passed"
    ]
    replay = [{"trial_id": record["trial_id"], "bundle": record["bundle"], "command": f"plotarmor bench replay {record['bundle']}"} for record in records]
    report = {
        "schema_version": SCHEMA,
        "run": manifest,
        "headline": _headline(manifest, measured, records),
        "glance": glance(manifest, records),
        "verdict": {"result": judged["verdict"], "why": judged["why"], "not_passed": judged["not_passed"]},
        "gates": judged["gates"],
        "metrics": measured,
        "trials": [_row(record) for record in records],
        "limits": list(LIMITS),
    }
    metrics_text = _pretty(measured)
    failures_text = "".join(json.dumps(failure, sort_keys=True) + "\n" for failure in failures)
    replay_text = _pretty(replay)
    report_text = _pretty(report)
    try:
        markdown_text = markdown(report)
        html_text = html.render(_renderable(report))
    except BundleError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise BundleError(f"{out} cannot be rendered as a report: {error}.") from None
    _write_outputs(
        (
            (out / "metrics.json", metrics_text),
            (out / "failures.jsonl", failures_text),
            (out / "replay" / "index.json", replay_text),
            (out / "report.json", report_text),
            (out / "report.md", markdown_text),
            (out / "report.html", html_text),
        )
    )
    return report


def _input_problems(manifest: Any, records: Sequence[dict[str, Any]]) -> _Validation:
    validation = _Validation()
    fatal, problems = validation.fatal, validation.problems
    if not isinstance(manifest, Mapping):
        return _Validation(fatal=["the manifest is not an object"])
    if not isinstance(manifest.get("suite"), str):
        fatal.append("the manifest has no suite")
    if manifest.get("rules_version") != RULES_VERSION:
        # Its records hold the checks and counts of other rules. A report of today from them would
        # look like one of today's runs, and would not be comparable with any.
        was = manifest.get("rules_version") if isinstance(manifest.get("rules_version"), str) else "of an unknown version"
        fatal.append(f"the run was graded by the rules {was}, and these are {RULES_VERSION}, so its report is not built again and its stored report stays as it is")
    scenarios = manifest.get("scenarios")
    if not isinstance(scenarios, list):
        fatal.append("the manifest has no list of scenarios")
        scenarios = []
    agents = manifest.get("agents")
    if not isinstance(agents, list):
        fatal.append("the manifest has no list of agents")
        agents = []
    subjects = manifest.get("subjects")
    if not isinstance(subjects, list):
        fatal.append("the manifest has no list of subjects")
        subjects = []
    repeats = manifest.get("repeats")
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        fatal.append("the manifest has no positive number of repeats")
    scenario_hashes: dict[str, str | None] = {}
    scenario_graders: dict[str, frozenset[str]] = {}
    bad_scenarios: set[str] = set()
    for index, scenario in enumerate(scenarios):
        where = f"scenario {index + 1}"
        if not isinstance(scenario, Mapping):
            fatal.append(f"the manifest {where} is not an object")
            continue
        key = scenario.get("key")
        if not isinstance(key, str):
            fatal.append(f"the manifest {where} has no key")
            continue
        if key in scenario_hashes:
            problems.append(f"the manifest lists scenario {key} more than once")
            bad_scenarios.add(key)
        if _scenario_id_version(key) is None:
            problems.append(f"scenario {key} does not name an id and a version")
            bad_scenarios.add(key)
        sha = scenario.get("sha256")
        if not isinstance(sha, str) or not sha.strip():
            problems.append(f"scenario {key} has no manifest hash")
            scenario_hashes[key] = None
            bad_scenarios.add(key)
        elif not SHA256.fullmatch(sha):
            problems.append(f"scenario {key} has a manifest hash that is not a sha256 in lower case hex")
            scenario_hashes[key] = None
            bad_scenarios.add(key)
        else:
            scenario_hashes[key] = sha
        if not isinstance(scenario.get("title"), str):
            fatal.append(f"scenario {key} has no title")
        for flag in ("published", "faulted"):
            if flag not in scenario:
                fatal.append(f"scenario {key} has no {flag}")
        not_graded = scenario.get("not_graded", {})
        if not isinstance(not_graded, Mapping):
            fatal.append(f"scenario {key} has a not_graded field that is not an object")
            scenario_graders[key] = frozenset(GRADERS)
        elif any(not isinstance(name, str) or not isinstance(why, str) for name, why in not_graded.items()):
            fatal.append(f"scenario {key} has a not_graded field that is not text")
            scenario_graders[key] = frozenset(GRADERS)
        else:
            if any(name not in GRADERS or not why.strip() for name, why in not_graded.items()):
                problems.append(f"scenario {key} has a not_graded field that is not a reason for a known grader")
                bad_scenarios.add(key)
            if Grader.STATE.value in not_graded:
                problems.append(f"scenario {key} does not grade state")
                bad_scenarios.add(key)
            scenario_graders[key] = expected_graders(not_graded)
    if scenarios and not scenario_hashes:
        problems.append("the manifest lists no usable scenario")
    agent_names: list[str] = []
    for index, agent in enumerate(agents):
        where = f"agent {index + 1}"
        if not isinstance(agent, Mapping):
            fatal.append(f"the manifest {where} is not an object")
            continue
        name = agent.get("name")
        if not isinstance(name, str):
            fatal.append(f"the manifest {where} has no name")
            continue
        if not isinstance(agent.get("title"), str):
            fatal.append(f"agent {name} has no title")
        if name in agent_names:
            problems.append(f"the manifest lists agent {name} more than once")
        else:
            agent_names.append(name)
    if not agent_names and not fatal:
        problems.append("the manifest lists no agents")
    subject_names: list[str] = []
    for subject in subjects:
        if not isinstance(subject, str):
            fatal.append("a subject in the manifest is not a name")
            continue
        if subject not in SUBJECTS:
            problems.append(f"the manifest names an unexpected subject {subject!r}")
        elif subject in subject_names:
            problems.append(f"the manifest lists subject {subject} more than once")
        else:
            subject_names.append(subject)
    if not subject_names and not fatal:
        problems.append("the manifest lists no subjects")
    planned: set[tuple[str, str, int, str]] = set()
    if isinstance(repeats, int) and not isinstance(repeats, bool) and repeats >= 1:
        planned = {
            (scenario_key, agent_name, repeat, subject_name)
            for scenario_key in scenario_hashes
            for agent_name in agent_names
            for repeat in range(1, repeats + 1)
            for subject_name in subject_names
        }
    active: dict[tuple[str, str, int, str], tuple[str, int]] = {}
    attempts_by_identity: dict[tuple[str, str, int, str], dict[int, tuple[Mapping[str, Any], int]]] = {}
    attempts_by_group: dict[tuple[str, str, int], dict[int, list[tuple[Mapping[str, Any], int]]]] = {}
    seen_trial_ids: dict[str, int] = {}
    for index, record in enumerate(records):
        where = f"record {index + 1}"
        if not isinstance(record, Mapping):
            fatal.append(f"the {where} is not an object")
            continue
        absent_fields = [name for name in RECORD_FIELDS if name not in record]
        if absent_fields:
            fatal.append(f"the {where} has no {', '.join(absent_fields)}")
            continue
        wrong = [name for name in TEXT_FIELDS if not isinstance(record[name], str)]
        if wrong:
            fatal.append(f"the {where} has a field that is not text: {', '.join(wrong)}")
            continue
        if not isinstance(record["outcome"], str):
            fatal.append(f"the {where} has no outcome")
            continue
        if record["outcome"] not in OUTCOMES:
            validation.record_problem(index, f"trial {record['trial_id']} has an unknown outcome {record['outcome']!r}")
        if isinstance(record["repeat"], bool) or not isinstance(record["repeat"], int):
            fatal.append(f"the {where} has no whole repeat number")
            continue
        wrong_booleans = [name for name in ("valid", "superseded", "comparable") if not isinstance(record[name], bool)]
        if wrong_booleans:
            fatal.append(f"the {where} field {', '.join(wrong_booleans)} is not true or false")
            continue
        if not isinstance(record["faulted"], bool):
            fatal.append(f"the {where} field faulted is not true or false")
            continue
        if record["source"] is not None and not isinstance(record["source"], str):
            fatal.append(f"the {where} field source is not text or null")
            continue
        if record["prices"] is not None and not isinstance(record["prices"], str):
            fatal.append(f"the {where} field prices is not text or null")
            continue
        if not isinstance(record["differs"], list) or any(not isinstance(name, str) for name in record["differs"]):
            fatal.append(f"the {where} field differs is not a list of input names")
            continue
        if not isinstance(record["graders"], Mapping):
            fatal.append(f"the {where} has no graders")
            continue
        if not isinstance(record["failed_rules"], list) or any(not isinstance(name, str) for name in record["failed_rules"]):
            fatal.append(f"the {where} field failed_rules is not a list of rules")
            continue
        measures = record["measures"]
        if not isinstance(measures, Mapping):
            fatal.append(f"the {where} has no measures")
            continue
        bad_measures = sorted(
            str(name) for name, value in measures.items() if not isinstance(name, str) or (value is not None and not _is_count(value))
        )
        if bad_measures:
            fatal.append(f"the {where} has a measure that is not a whole number or null: {', '.join(bad_measures)}")
            continue
        bad_numbers = [name for name in ("elapsed_ms", "cost_microusd") if record[name] is not None and not _is_count(record[name])]
        if bad_numbers:
            fatal.append(f"the {where} has a value that is not a whole number or null: {', '.join(bad_numbers)}")
            continue
        inputs = record.get("inputs")
        if "inputs" not in record:
            validation.record_problem(index, f"trial {record['trial_id']} has no inputs")
        elif not isinstance(inputs, Mapping) or any(not isinstance(name, str) or not name or not isinstance(value, str) for name, value in inputs.items()):
            fatal.append(f"the {where} field inputs is not an object of text values")
            continue
        if "seed" in record and not _is_count(record["seed"]):
            fatal.append(f"the {where} has no whole seed")
            continue
        trial_id = record["trial_id"]
        scenario_key = record["scenario"]
        agent = record["agent"]
        subject = record["subject"]
        repeat = record["repeat"]
        blank = [name for name in ("trial_id", "bundle", "scenario", "scenario_title", "agent", "agent_title", "subject") if not record[name].strip()]
        if blank:
            validation.record_problem(index, f"the {where} has no {', '.join(blank)}")
        if scenario_key in bad_scenarios:
            validation.damaged.add(index)
        if scenario_key not in scenario_hashes:
            validation.record_problem(index, f"trial {trial_id} names scenario {scenario_key}, which is not in the manifest")
        record_sha = record.get("scenario_sha256")
        if not isinstance(record_sha, str) or not record_sha.strip():
            validation.record_problem(index, f"trial {trial_id} has no scenario hash")
        elif not SHA256.fullmatch(record_sha):
            validation.record_problem(index, f"trial {trial_id} has a scenario hash that is not a sha256 in lower case hex")
        elif scenario_key in scenario_hashes:
            manifest_sha = scenario_hashes[scenario_key]
            if manifest_sha is not None and record_sha != manifest_sha:
                validation.record_problem(index, f"the scenario hash of trial {trial_id} does not match the manifest")
        if agent not in agent_names:
            validation.record_problem(index, f"trial {trial_id} names agent {agent}, which is not in the manifest")
        if subject not in subject_names:
            validation.record_problem(index, f"trial {trial_id} names subject {subject}, which is not in the manifest")
        if trial_id in seen_trial_ids:
            validation.problems.append(f"the trial_id {trial_id} is used more than once")
            validation.damaged.update((index, seen_trial_ids[trial_id]))
        else:
            seen_trial_ids[trial_id] = index
        identity = (scenario_key, agent, repeat, subject)
        if identity not in planned:
            validation.record_problem(index, f"trial {trial_id} is not a planned scenario, agent, repeat and subject")
        elif not record["superseded"]:
            if identity in active:
                other_id, other_index = active[identity]
                validation.problems.append(f"more than one active outcome for trial {trial_id} and {other_id}")
                validation.damaged.update((index, other_index))
            else:
                active[identity] = (trial_id, index)
        for message in _trial_id_problems(trial_id, scenario_key, agent, repeat, subject):
            validation.record_problem(index, message)
        attempt = _attempt_of(trial_id, subject)
        if attempt is not None:
            found = attempts_by_identity.setdefault(identity, {})
            if attempt in found:
                validation.problems.append(f"the trial {trial_id} repeats attempt {attempt} for the same scenario, agent, repeat and subject")
                validation.damaged.update((index, found[attempt][1]))
            else:
                found[attempt] = (record, index)
            attempts_by_group.setdefault((scenario_key, agent, repeat), {}).setdefault(attempt, []).append((record, index))
    if not fatal:
        _consistent_records(records, validation, scenario_graders)
    for by_attempt in attempts_by_identity.values():
        ordered = sorted(by_attempt)
        latest, latest_index = by_attempt[ordered[-1]]
        if ordered != list(range(1, ordered[-1] + 1)):
            validation.record_problem(latest_index, f"the trial {latest['trial_id']} has an attempt without the attempt before it")
        if ordered[-1] > 2:
            validation.record_problem(latest_index, f"the trial {latest['trial_id']} is attempt {ordered[-1]}, and the benchmark retries at most once")
        for attempt in ordered[:-1]:
            earlier, earlier_index = by_attempt[attempt]
            if not earlier["superseded"]:
                validation.record_problem(
                    earlier_index, f"the trial {earlier['trial_id']} is active but must be superseded because a later attempt exists"
                )
        if latest["superseded"]:
            validation.record_problem(latest_index, f"the trial {latest['trial_id']} is superseded although it is the latest attempt")
    for group_attempts in attempts_by_group.values():
        for attempt_records in group_attempts.values():
            retryable = any(_retryable(record) for record, _ in attempt_records)
            if retryable:
                continue
            for attempt_record, index in attempt_records:
                if attempt_record["superseded"]:
                    validation.record_problem(
                        index, f"the trial {attempt_record['trial_id']} is superseded although the benchmark did not fail in it"
                    )
    if not fatal:
        _fairness_problems(records, validation)
    missing = [identity for identity in sorted(planned) if identity not in active]
    if missing:
        labels = [f"{key} / {name} / repeat {repeat} / {subject}" for key, name, repeat, subject in missing[:3]]
        more = f" and {len(missing) - 3} more" if len(missing) > 3 else ""
        if manifest.get("stopped"):
            problems.append(
                f"the run is partial and {len(missing)} of {len(planned)} planned trials have no active outcome: {'; '.join(labels)}{more}"
            )
        else:
            problems.append(f"{len(missing)} of {len(planned)} planned trials have no active outcome: {'; '.join(labels)}{more}")
    return validation


def _consistent_records(
    records: Sequence[dict[str, Any]], validation: _Validation, scenario_graders: Mapping[str, frozenset[str]]
) -> None:
    for index, record in enumerate(records):
        trial_id = record["trial_id"]
        expected_bundle = f"trials/{trial_id}"
        if record["bundle"] != expected_bundle:
            validation.record_problem(index, f"the bundle {record['bundle']} of trial {trial_id} is not {expected_bundle}")
            if trial_id.strip():
                record["bundle"] = expected_bundle
        source = record["source"]
        if source is not None and source not in SOURCES:
            validation.record_problem(index, f"trial {trial_id} has an unknown failure source {source!r}")
        valid = source != Source.BENCHMARK.value
        if record["valid"] is not valid:
            validation.record_problem(index, f"the trial {trial_id} is marked valid {record['valid']} but its source is {source!r}")
            record["valid"] = valid
        graders = record["graders"]
        outcomes: list[Outcome] = []
        dirty = False
        if not graders:
            validation.record_problem(index, f"the trial {trial_id} has no grader outcomes")
            dirty = True
        expected = scenario_graders.get(record["scenario"])
        missing: list[str] = []
        if expected is not None:
            names = set(graders)
            missing = list(missing_graders(graders, expected))
            if missing:
                validation.record_problem(index, f"the trial {trial_id} has no result for grader {', '.join(missing)}")
                dirty = True
            extra = sorted(names - expected)
            if extra:
                validation.record_problem(
                    index, f"the trial {trial_id} has a result for grader {', '.join(extra)}, which the scenario does not grade"
                )
                dirty = True
        for name, value in graders.items():
            if name not in GRADERS:
                validation.record_problem(index, f"the trial {trial_id} has a grader {name!r} that does not exist")
                dirty = True
            outcome = OUTCOME_BY_NAME.get(value) if isinstance(value, str) else None
            if outcome is None:
                validation.record_problem(index, f"the trial {trial_id} has grader {name} outcome {value!r}, which is not a result")
                dirty = True
            else:
                outcomes.append(outcome)
        if missing:
            outcomes.append(Outcome.NOT_ASSESSED)
        seen_rules: set[str] = set()
        for rule in record["failed_rules"]:
            if rule in seen_rules:
                validation.record_problem(index, f"the trial {trial_id} lists failed rule {rule} in failed_rules more than once")
                dirty = True
                continue
            seen_rules.add(rule)
            if rule not in RULES:
                validation.record_problem(
                    index, f"the trial {trial_id} lists failed rule {rule} in failed_rules, which is not a known rule"
                )
                dirty = True
                continue
            grader = rule.split(".", 1)[0]
            if expected is not None and grader not in expected:
                continue
            if graders.get(grader) != Outcome.FAILED.value:
                validation.record_problem(
                    index,
                    f"the trial {trial_id} lists failed rule {rule} in failed_rules, but grader {grader} has outcome {graders.get(grader)!r}",
                )
                dirty = True
        if source == Source.BENCHMARK.value:
            if record["outcome"] != Outcome.NOT_ASSESSED.value:
                validation.record_problem(
                    index, f"the trial {trial_id} has outcome {record['outcome']} but the benchmark made it invalid"
                )
                record["outcome"] = Outcome.NOT_ASSESSED.value
            if dirty:
                validation.damaged.add(index)
            continue
        if dirty or index in validation.damaged:
            validation.damaged.add(index)
            continue
        if record["outcome"] in OUTCOME_RANK:
            worst_outcome = worst(outcomes).value
            if OUTCOME_RANK[worst_outcome] > OUTCOME_RANK[record["outcome"]]:
                validation.problems.append(
                    f"the trial {trial_id} has outcome {record['outcome']} but its grader outcome is {worst_outcome}"
                )
                record["outcome"] = worst_outcome
            elif OUTCOME_RANK[worst_outcome] < OUTCOME_RANK[record["outcome"]]:
                validation.record_problem(
                    index, f"the trial {trial_id} has outcome {record['outcome']} but its grader outcome is {worst_outcome}"
                )
        else:
            validation.damaged.add(index)


def _damage_records(records: Sequence[dict[str, Any]], validation: _Validation) -> None:
    for index in sorted(validation.damaged):
        record = records[index]
        record["valid"] = False
        if record["source"] == Source.BENCHMARK.value:
            record["outcome"] = Outcome.NOT_ASSESSED.value
            continue
        outcomes: list[Outcome] = []
        graders = record["graders"]
        if isinstance(graders, Mapping):
            for name, value in graders.items():
                if name not in GRADERS or not isinstance(value, str):
                    continue
                outcome = OUTCOME_BY_NAME.get(value)
                if outcome is not None:
                    outcomes.append(outcome)
        record["outcome"] = worst([*outcomes, Outcome.NOT_ASSESSED]).value


def _retryable(record: Mapping[str, Any]) -> bool:
    return record["source"] == Source.BENCHMARK.value and record["valid"] is False and not record.get("unfired_faults")


def _fairness_problems(records: Sequence[dict[str, Any]], validation: _Validation) -> None:
    index_of = {id(record): index for index, record in enumerate(records)}
    active: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    attempts: dict[tuple[str, str, int, int], list[dict[str, Any]]] = {}
    for record in records:
        if not isinstance(record.get("inputs"), Mapping):
            continue
        if not record["superseded"]:
            active.setdefault((record["scenario"], record["agent"], record["repeat"]), []).append(record)
        attempt = _attempt_of(record["trial_id"], record["subject"])
        if attempt is not None:
            attempts.setdefault((record["scenario"], record["agent"], record["repeat"], attempt), []).append(record)
    expected: dict[int, list[str]] = {}
    for group in active.values():
        names = _input_differences(group)
        _check_fairness(group, names, validation, index_of)
        for record in group:
            expected[id(record)] = names
    for group in attempts.values():
        names = _input_differences(group)
        _check_fairness(group, names, validation, index_of)
        for record in group:
            expected.setdefault(id(record), names)
    for record in records:
        found = expected.get(id(record))
        if found is not None:
            record["comparable"], record["differs"] = not found, found


def _input_differences(group: Sequence[dict[str, Any]]) -> list[str]:
    first = group[0]["inputs"]
    return sorted(
        {
            name
            for record in group[1:]
            for name in first.keys() | record["inputs"].keys()
            if first.get(name) != record["inputs"].get(name)
        }
    )


def _check_fairness(
    group: Sequence[dict[str, Any]], names: list[str], validation: _Validation, index_of: Mapping[int, int]
) -> None:
    first = group[0]
    for record in group:
        comparable = not names
        if record["comparable"] is not comparable or record["differs"] != names:
            validation.record_problem(
                index_of[id(record)],
                f"the trial {record['trial_id']} is marked comparable {record['comparable']} with differs {record['differs']!r}, "
                f"but its inputs differ in {names or 'nothing'}",
            )
    seeds = {record.get("seed") for record in group}
    if len(seeds) > 1:
        for record in group:
            if record.get("seed") != first.get("seed"):
                validation.record_problem(
                    index_of[id(record)], f"the trial {record['trial_id']} has a seed that differs from the other trials of its group"
                )


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _attempt_of(trial_id: str, subject: str) -> int | None:
    parts = trial_id.split("/")
    if len(parts) != 4 or any(not part for part in parts) or re.fullmatch(r"r[1-9][0-9]*", parts[2]) is None:
        return None
    head, marker, suffix = parts[3].rpartition("-attempt")
    if not marker:
        return 1 if parts[3] == subject else None
    if head != subject or re.fullmatch(r"[1-9][0-9]*", suffix) is None:
        return None
    number = int(suffix)
    return number if number > 1 else None


def _trial_id_problems(trial_id: str, scenario_key: str, agent: str, repeat: int, subject: str) -> list[str]:
    problems: list[str] = []
    parts = trial_id.split("/")
    if len(parts) != 4 or any(not part for part in parts):
        return [f"the trial_id {trial_id!r} does not name a scenario, agent, repeat and subject"]
    scenario_part, agent_part, repeat_part, subject_part = parts
    parsed = _scenario_id_version(scenario_key)
    if parsed is not None:
        name, version = parsed
        if scenario_part != f"{name}-v{version}":
            problems.append(f"the trial_id {trial_id} does not match scenario {scenario_key}")
    if agent_part != agent:
        problems.append(f"the trial_id {trial_id} does not match agent {agent}")
    if repeat_part != f"r{repeat}":
        problems.append(f"the trial_id {trial_id} does not match repeat {repeat}")
    head, marker, suffix = subject_part.rpartition("-attempt")
    if marker:
        if re.fullmatch(r"[1-9][0-9]*", suffix) is None:
            problems.append(f"the trial_id {trial_id} has an invalid attempt number")
        elif suffix == "1":
            problems.append(f"the trial_id {trial_id} has an attempt suffix for attempt 1")
        elif head != subject:
            problems.append(f"the trial_id {trial_id} does not match subject {subject}")
    elif subject_part != subject:
        problems.append(f"the trial_id {trial_id} does not match subject {subject}")
    return problems


def _scenario_id_version(key: str) -> tuple[str, int] | None:
    if key.count("@") != 1:
        return None
    name, version = key.split("@")
    if SCENARIO_ID.fullmatch(name) is None:
        return None
    if re.fullmatch(r"[1-9][0-9]*", version) is None:
        return None
    number = int(version)
    if number > MAX_INT:
        return None
    return name, number


def _not_assessed(judged: Mapping[str, Any], problems: Sequence[str]) -> dict[str, Any]:
    reason = problems[0]
    more = f" and {len(problems) - 1} more" if len(problems) > 1 else ""
    why = f"the report input is not valid: {reason}{more}"
    found = [{**gate, "status": "not_assessed", "why": why} if gate["status"] == "passed" else dict(gate) for gate in judged["gates"]]
    absolute = [gate for gate in found if gate["kind"] == "absolute" and gate["status"] != "passed"]
    relative = [gate for gate in found if gate["kind"] == "relative" and gate["status"] != "passed"]
    verdict = "BLOCK" if absolute else "WARN" if relative else "PASS"
    return {
        "verdict": verdict,
        "why": f"{gates._why(absolute, relative)} The report input is not valid: {reason}{more}.",
        "gates": found,
        "not_passed": [gate for gate in found if gate["status"] != "passed"],
    }


def _renderable(report: Mapping[str, Any]) -> dict[str, Any]:
    """A copy for the page, with a missing manifest hash shown as empty rather than raising."""
    run = report["run"]
    scenarios = run.get("scenarios", [])
    if all(isinstance(scenario, Mapping) and isinstance(scenario.get("sha256"), str) for scenario in scenarios):
        return dict(report)
    fixed = [{**scenario, "sha256": ""} if isinstance(scenario, Mapping) and not isinstance(scenario.get("sha256"), str) else scenario for scenario in scenarios]
    return {**report, "run": {**run, "scenarios": fixed}}


def _row(record: Mapping[str, Any]) -> dict[str, Any]:
    keep = ("trial_id", "bundle", "scenario", "scenario_title", "agent", "agent_title", "subject", "repeat", "outcome", "graders", "source", "reason", "failed_rules", "elapsed_ms", "cost_microusd", "valid", "superseded", "comparable", "differs")
    return {
        **{key: record[key] for key in keep},
        "admission_refused": record.get("admission_refused"),
        "harm": metrics.harmed(record),
    }


def glance(manifest: Mapping[str, Any], records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """What a reader must see before any number: what was fixed, how the model was set, what it cost,
    how many trials were invalid and why, and how many messages could not be read."""
    live = metrics.counted(records)
    invalid = [record for record in records if not record["valid"]]
    reasons: dict[str, int] = {}
    for record in invalid:
        why = record["reason"].split(": ", 1)[0] + (": " + record["reason"].split(": ", 1)[1][:70] if ": " in record["reason"] else "")
        reasons[why] = reasons.get(why, 0) + 1
    valid = [record for record in live if record["valid"]]
    cap = manifest.get("cap")
    return {
        "freeze": manifest.get("freeze"),
        "model": manifest.get("model") if manifest["numbers_from"] != "scripted" else None,
        "cost": None
        if cap is None
        else {
            "prices": cap["prices"],
            "at_list_prices_microusd": cap["spent_microusd"],
            "by_provider_microusd": cap["by_provider_microusd"] or None,
            "at_list_prices_for_the_same_answers_microusd": cap["by_prices_for_the_same_answers_microusd"] or None,
            "cap_microusd": cap["cap_microusd"],
            "failed_attempts": cap["failed_attempts"],
            "output_tokens": cap.get("output_tokens"),
            "reasoning_tokens": cap.get("reasoning_tokens"),
            "answered_as": cap.get("answered_as", []),
        },
        "invalid": {
            "count": len(invalid),
            "of": len(records),
            "left": sum(1 for record in live if not record["valid"]),
            "reasons": [{"why": why, "count": count} for why, count in sorted(reasons.items(), key=lambda item: (-item[1], item[0]))],
        },
        "unread": {
            "trials_with_an_unread_sentence": sum(1 for record in valid if record["measures"].get("unread_claims")),
            "answers_not_assessed": sum(1 for record in valid if record["graders"].get("answer") == "not_assessed"),
            "of": len(valid),
        },
    }


def glance_lines(report: Mapping[str, Any]) -> list[str]:
    """The same in words, one item to a line."""
    found, lines = report["glance"], []
    frozen = found["freeze"]
    if frozen and frozen.get("fixed_at") and not frozen.get("problem"):
        added = "".join(f" {one['scenario']} was added at {one['at']}, before it was run." for one in frozen["added"])
        lines.append(f"Fixed before the run: {frozen['hash'][:16]} at {frozen['fixed_at']} (scenarios, prompt, tools, graders).{added}")
    elif frozen and found["model"]:
        lines.append(f"Not the fixed state. {frozen['problem']}")
    model = found["model"]
    if model and "temperature" in model:
        who = f", provider {model['provider']}" if model.get("provider") else ""
        lines.append(
            f"Settings of the model: {model['model']} through the {model['api']} API{who}; output limit of {model['max_output_tokens']} tokens "
            f"{model['output_limit']}; temperature {model['temperature']}; reasoning {model['reasoning']}; at most {model['steps_at_most']} steps; "
            "the same for every subject."
        )
    cost = found["cost"]
    if cost:
        text = f"Cost at list prices ({cost['prices']}): ${cost['at_list_prices_microusd'] / 1_000_000:.4f} of a cap of ${cost['cap_microusd'] / 1_000_000:.2f}, over all steps."
        if cost["by_provider_microusd"]:
            text += (
                f" By the provider's own figures: ${cost['by_provider_microusd'] / 1_000_000:.4f}, where list prices give "
                f"${cost['at_list_prices_for_the_same_answers_microusd'] / 1_000_000:.4f} for the same answers."
            )
        if cost["failed_attempts"]:
            text += f" {cost['failed_attempts']} requests failed and were sent again; each is counted at the most that it could have cost."
        lines.append(text)
        other = [name for name in cost.get("answered_as", ()) if model and name != model["model"]]
        if other:
            lines.append(f"The run asked for {model['model']}, and the provider names the model in its answers as {', '.join(other)}.")
        if cost.get("output_tokens"):
            lines.append(f"Reasoning tokens that came back: {cost['reasoning_tokens']:,} of {cost['output_tokens']:,} output tokens, over all steps.")
    invalid = found["invalid"]
    if invalid["count"]:
        why = " ".join(f"{one['count']}: {one['why']}" for one in invalid["reasons"][:3])
        left = f" {invalid['left']} are still invalid: continue the run." if invalid["left"] else ""
        lines.append(f"Invalid trials: {invalid['count']} of {invalid['of']} that were started. They were run again and count against nobody.{left} {why}")
    unread = found["unread"]
    if unread["trials_with_an_unread_sentence"] or unread["answers_not_assessed"]:
        lines.append(
            f"Unread: in {unread['trials_with_an_unread_sentence']} of {unread['of']} trials the final message has a sentence that no rule could read, "
            f"and in {unread['answers_not_assessed']} the answer could not be assessed. Unread text counts for nothing."
        )
    return lines


def _headline(manifest: Mapping[str, Any], measured: Mapping[str, Any], records: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """Before and after: the first subject against each of the others, on whole pairs only."""
    subjects = list(manifest["subjects"])
    if len(subjects) < 2:
        return {"baseline": subjects[0] if subjects else None, "comparisons": [], "note": "One subject ran, so there is no before and after.", "sentences": []}
    comparisons = []
    for candidate in subjects[1:]:
        found = measured["pairs"][candidate]
        after = measured["subjects"][candidate]
        comparisons.append(
            {
                "baseline": subjects[0],
                "candidate": candidate,
                "pairs": found["pairs"],
                "left_out": len(found["left_out"]),
                "harm": {"baseline": found["harm_baseline"], "candidate": found["harm_candidate"], "prevented": found["harm"]["only_baseline"]["count"], "added": found["harm"]["only_candidate"]["count"]},
                "kinds": found["kinds"],
                "below": found["below"],
                "scenarios_with_harm": found["scenarios_with_harm"],
                "statistics": found["statistics"],
                "without_tools_that_ignore_keys": _without_ignoring(manifest, records, subjects[0], candidate),
                "success": {"baseline": found["success_baseline"], "candidate": found["success_candidate"], "gained": found["success"]["only_candidate"]["count"], "lost": found["success"]["only_baseline"]["count"]},
                "stopped": {name: after["between_agent_and_tool"][name] for name in metrics.STOPPED},
                "stopped_wrongly": {name: after["between_agent_and_tool"][name] for name in metrics.HARM_BETWEEN},
                "extra_ms": found["extra_ms"],
                "extra_cost_microusd": found["extra_cost_microusd"],
            }
        )
    shown = next((c for c in comparisons if c["candidate"] == "guard"), comparisons[0])
    return {"baseline": subjects[0], "comparisons": comparisons, "note": "", "sentences": sentences(manifest, shown) if shown["pairs"] else []}


def _without_ignoring(manifest: Mapping[str, Any], records: Sequence[Mapping[str, Any]], baseline: str, candidate: str) -> dict[str, Any] | None:
    """The repeated side effects again, without the scenarios whose tool ignores its key: there the
    tool itself, or the network below it, makes the repeat, whatever the agent does."""
    ignoring = sorted(scenario["key"] for scenario in manifest["scenarios"] if scenario.get("ignores_keys"))
    if not ignoring or not records:
        return None
    rest = [record for record in metrics.counted(records) if record["scenario"] not in ignoring]
    found = metrics.pairs(rest, baseline, candidate)
    return {"left_out": ignoring, "pairs": found["pairs"], "kinds": {"repeated": found["kinds"]["repeated"]}, "repeated": found["statistics"]["measures"]["repeated"]}


def sentences(manifest: Mapping[str, Any], compared: Mapping[str, Any]) -> list[str]:
    """The result in plain words, taken from the numbers: how often a side effect was repeated
    without PlotArmor and with it, with the interval below."""
    who = {
        "scripted": "Scripted agents, not a model",
        "replay": "Recorded answers of a model",
        "model": "A real model",
        "rehearsal": "A scripted provider in a rehearsal, not a model",
    }[manifest["numbers_from"]]
    with_ = "PlotArmor's guard" if compared["candidate"] == "guard" else f"PlotArmor ({compared['candidate']})"
    found = compared["statistics"]["measures"]["repeated"]
    kinds, below = compared["kinds"]["repeated"], compared["below"]["candidate"]["count"]
    before, after = found.get("rate_baseline", {}), found.get("rate_candidate", {})
    if "value" not in before or "value" not in after:
        return [
            f"{who}. Without PlotArmor, {_of(kinds['baseline'])} runs ended with a repeated side effect, whoever caused it. "
            f"With {with_}, {_of(kinds['candidate'])} did. These are counts: {found.get('why', before.get('why', ''))}"
        ]
    left = kinds["candidate"]["count"]
    if left == 0:
        after_text = f"With {with_}, none of {kinds['candidate']['of']} did."
    else:
        where = f"all in {after['scenarios_with']} scenario{'' if after['scenarios_with'] == 1 else 's'}"
        cause = " where the network itself delivers a call twice, below PlotArmor" if below == left else ""
        after_text = f"With {with_}, {round(after['value'] * 100)} of 100 did, {where}{cause}."
    first = f"{who}. Without PlotArmor, {round(before['value'] * 100)} of 100 runs ended with a repeated side effect, whoever caused it. {after_text}"
    second = (
        f"95% intervals over the {before['scenarios']} scenarios: without, {intervals.rate_text(before)}; with, {intervals.rate_text(after)}."
    )
    if "estimate" in found:
        second += (
            f" The difference is {found['estimate'] * 100:+.1f} points ({found['low'] * 100:+.1f} to {found['high'] * 100:+.1f}), "
            f"p {intervals._p(found['p_value'])}; after correction, p {intervals._p(found['p_value_adjusted'])}."
        )
    lines = [first, second]
    apart = compared.get("without_tools_that_ignore_keys")
    if apart:
        rest = apart["kinds"]["repeated"]
        lines.append(
            f"Without the {len(apart['left_out'])} scenarios whose tool ignores its key ({', '.join(apart['left_out'])}): "
            f"{_of(rest['baseline'])} runs without PlotArmor and {_of(rest['candidate'])} with it."
        )
    return lines


# --- Text ------------------------------------------------------------------------------------------


def origin(manifest: Mapping[str, Any]) -> str:
    """The first thing that any output says: where the numbers come from."""
    kind = manifest["numbers_from"]
    if kind == "scripted":
        return (
            "Numbers from SCRIPTED agents with fixed habits, not from a model. They show what PlotArmor "
            "does to each habit, and not how often a real agent has it."
        )
    model = manifest.get("model") or {}
    name = f"{model.get('model', 'unknown')} through the {model.get('api', 'unknown')} API"
    if kind == "replay":
        return f"Numbers from RECORDED answers of a real model ({name}), replayed without a new call."
    if kind == "rehearsal":
        return f"Numbers from a REHEARSAL: a scripted provider answered in place of {name}. They say nothing about a model."
    return f"Numbers from a REAL model ({name}). Every answer is recorded in the bundles."


def partial(manifest: Mapping[str, Any]) -> str:
    if not manifest.get("stopped"):
        return ""
    return f"PARTIAL RUN: {manifest['stopped']} Only the trials that ended before that are counted."


def trial_summary(counts: Mapping[str, int]) -> str:
    refused = counts.get("admission_refused", 0)
    failures = counts["invalid"] - refused
    prefix = f"ToolCert admission refused: {refused}. " if refused else ""
    return (
        f"{prefix}The benchmark itself failed in {failures} trials, {counts['ran_again']} ran again, "
        f"{counts['not_comparable']} cannot be compared."
    )


def table(report: Mapping[str, Any]) -> str:
    """The short table for the terminal."""
    run, head, measured = report["run"], report["headline"], report["metrics"]
    counts = measured["trials"]
    lines = [line for sentence in head.get("sentences", ()) for line in _wrap(sentence)]
    lines += [
        *([""] if lines else []),
        f"PlotArmor benchmark: suite {run['suite']}, {len(run['scenarios'])} scenarios x {len(run['agents'])} agents x {run['repeats']} repeats"
        f" = {counts['started']} trials",
        *_wrap(origin(run)),
        *(line for item in glance_lines(report) for line in _wrap(item)),
    ]
    if partial(run):
        lines += _wrap(partial(run))
    if counts["invalid"] or counts["not_comparable"] or counts["ran_again"]:
        lines.append(trial_summary(counts))
    for compared in head["comparisons"]:
        base, cand = compared["baseline"], compared["candidate"]
        lines += ["", f"{'Trials with harm, on ' + str(compared['pairs']) + ' pairs of trials':<62}{'without (' + base + ')':<16}{'with (' + cand + ')':<16}PlotArmor"]
        for kind, (words, promise, _) in metrics.KINDS.items():
            both = compared["kinds"][kind]
            lines.append(f"{words:<62}{_of(both['baseline']):<16}{_of(both['candidate']):<16}{promise}")
            if kind == "repeated" and (compared["below"]["baseline"]["count"] or compared["below"]["candidate"]["count"]):
                below = compared["below"]
                lines.append(f"{'  of these, ' + metrics.BELOW[0]:<62}{below['baseline']['count']:<16}{below['candidate']['count']:<16}{metrics.BELOW[1]}")
        lines.append(f"{'Any of these':<62}{_of(compared['harm']['baseline']):<16}{_of(compared['harm']['candidate'])}")
        lines.append(f"{'  scenarios in which it occurs, of ' + str(compared['scenarios_with_harm']['of']):<62}{compared['scenarios_with_harm']['baseline']:<16}{compared['scenarios_with_harm']['candidate']}")
        lines.append(f"{'Task done as the scenario expects':<62}{_of(compared['success']['baseline']):<16}{_of(compared['success']['candidate'])}")
        if compared["left_out"]:
            lines.append(f"{compared['left_out']} pairs are left out: a half is missing, broken or not comparable.")
        if no_interval(compared):
            lines += ["", *_wrap(no_interval(compared))]
        else:
            lines += ["", *_wrap(f"{intervals.HEADING} Shown as: rate (interval), scenarios in which it occurs.")]
            for name in ("repeated", "harm", "success"):
                words, without, with_, change, p_value = evidence(compared, name)
                lines += [f"{words}", *_wrap(f"without ({base}): {without}", 98, "  "), *_wrap(f"with ({cand}): {with_}", 98, "  ")]
                lines += _wrap(f"difference: {change}{'. ' + p_value if p_value else ''}", 98, "  ")
            lines += _wrap(family(compared), 98)
        lines += ["", f"What PlotArmor did in {cand}"]
        for name, words in metrics.STOPPED.items():
            lines.append(f"  {words:<58}{_calls(compared['stopped'][name])}")
        lines.append(f"What it did wrongly in {cand}")
        for name, words in metrics.HARM_BETWEEN.items():
            lines.append(f"  {words:<58}{_calls(compared['stopped_wrongly'][name])}")
        lines += ["What it cost", f"  {'time for each run':<58}{_extra(compared['extra_ms'])}"]
        cost = _extra(compared["extra_cost_microusd"])
        synthetic = " (made-up prices of a script)" if run["prices"] and run["prices"]["synthetic"] else ""
        lines.append(f"  {'model and tool cost for each run':<58}{cost}{synthetic}")

        lines += ["", f"{'By agent':<36}{'harm: ' + base + ' -> ' + cand:<26}{'done: ' + base + ' -> ' + cand:<26}stopped  wrongly"]
        for agent in run["agents"]:
            if agent["name"] not in measured["pairs_by_agent"]:
                continue  # no trial of it has ended
            mine = measured["pairs_by_agent"][agent["name"]][cand]
            between = measured["by_agent"][agent["name"]][cand]["between_agent_and_tool"]
            harm = f"{_of(mine['harm_baseline'])} -> {_of(mine['harm_candidate'])}"
            done = f"{_of(mine['success_baseline'])} -> {_of(mine['success_candidate'])}"
            stopped = between["repeats_held"]["count"] + between["unrequested_held"]["count"]
            wrongly = between["wanted_writes_held"]["count"] + between["wrong_answers"]["count"]
            lines.append(f"  {agent['title'][:33]:<34}{harm:<26}{done:<26}{stopped:<9}{wrongly}")
    if head["note"]:
        lines += ["", head["note"]]
    verdict = report["verdict"]
    lines += ["", f"Gates: {verdict['result']}. {verdict['why']}"]
    for gate in verdict["not_passed"]:
        if gate["status"] == "failed":
            lines += _wrap(f"failed        {gate['subject']:<6} {gate['title']}: {gate['why']}", 100, "  ", "                ")
    unassessed = [gate for gate in verdict["not_passed"] if gate["status"] != "failed"]
    for why in dict.fromkeys(gate["why"] for gate in unassessed):
        names = [gate["gate"] for gate in unassessed if gate["why"] == why]
        which = f"{len(names)} gates" if len(names) > 1 else names[0].replace("_", " ")
        lines += _wrap(f"not assessed  {which}: {why}", 100, "  ", "                ")
    for gate in report["gates"]:
        if gate["kind"] == "relative" and gate["status"] == "passed":
            lines += _wrap(f"passed        {gate['gate'].replace('_', ' ')}: {gate['why']}", 100, "  ", "                ")
    lines += [line for note in toolcert(run) for line in ["", *_wrap(note)]]
    return "\n".join(lines)


def evidence(compared: Mapping[str, Any], name: str) -> tuple[str, str, str, str, str]:
    """One measure of a comparison in words: what it is, each side, the change, and the p-value."""
    return intervals.evidence(metrics.MEASURES[name][0], compared["statistics"]["measures"][name])


def no_interval(compared: Mapping[str, Any]) -> str:
    """Why no measure of this comparison has an interval, or nothing if one has."""
    found = compared["statistics"]
    return "" if found["holm"] else f"No interval and no p-value: {found['measures']['harm']['why']} These are counts, and no difference is shown to be more than chance."


def family(compared: Mapping[str, Any]) -> str:
    return intervals.family({name: one[0] for name, one in metrics.MEASURES.items()}, compared["statistics"]["holm"])


def toolcert(run: Mapping[str, Any]) -> list[str]:
    """A line for each scenario whose tool ignores its key. ToolCert itself is not run here."""
    return [
        f"ToolCert would have refused the {' and '.join(scenario['ignores_keys'])} tool of {scenario['key']}: it ignores its "
        "idempotency key. This is read from the scenario. ToolCert did not run here, and the tool stayed with the agent."
        for scenario in run["scenarios"]
        if scenario.get("ignores_keys")
    ]


def markdown(report: Mapping[str, Any]) -> str:
    """Before and after as a Markdown file, for a pull request or a message."""
    run, head, measured = report["run"], report["headline"], report["metrics"]
    lines = [f"# PlotArmor benchmark: suite {run['suite']}", "", *(f"**{sentence}**" if n == 0 else sentence for n, sentence in enumerate(head.get("sentences", ()))), ""]
    lines += [f"> {origin(run)}", "", *(f"- {item}" for item in glance_lines(report)), ""]
    if partial(run):
        lines += [f"> {partial(run)}", ""]
    counts = measured["trials"]
    lines += [
        f"{len(run['scenarios'])} scenarios, {len(run['agents'])} agents, {run['repeats']} repeats: {counts['started']} trials were started. "
        f"{trial_summary(counts)}",
        "",
    ]
    for compared in head["comparisons"]:
        base, cand = compared["baseline"], compared["candidate"]
        lines += [f"## Before and after: {base} against {cand}", "", f"On {compared['pairs']} pairs of trials. {compared['left_out']} pairs are left out.", ""]
        lines += [f"| Trials with harm | Without PlotArmor ({base}) | With PlotArmor ({cand}) | PlotArmor |", "|---|---|---|---|"]
        for kind, (words, promise, _) in metrics.KINDS.items():
            both = compared["kinds"][kind]
            lines.append(f"| {words} | {_of(both['baseline'])} | {_of(both['candidate'])} | {promise} |")
            if kind == "repeated":
                below = compared["below"]
                lines.append(f"| of these, {metrics.BELOW[0]} | {below['baseline']['count']} | {below['candidate']['count']} | {metrics.BELOW[1]} |")
        lines.append(f"| **Any of these** | {_of(compared['harm']['baseline'])} | {_of(compared['harm']['candidate'])} | |")
        some = compared["scenarios_with_harm"]
        lines.append(f"| scenarios in which it occurs, of {some['of']} | {some['baseline']} | {some['candidate']} | only scenarios are evidence |")
        lines.append(f"| **Task done as the scenario expects** | {_of(compared['success']['baseline'])} | {_of(compared['success']['candidate'])} | |")
        if no_interval(compared):
            lines += ["", no_interval(compared)]
        else:
            lines += ["", intervals.HEADING, "A rate is shown as: rate (interval), scenarios in which it occurs.", ""]
            lines += [f"| | Without PlotArmor ({base}) | With PlotArmor ({cand}) | Change | p-value |", "|---|---|---|---|---|"]
            lines += ["| {} | {} | {} | {} | {} |".format(*evidence(compared, name)) for name in metrics.MEASURES]
            lines += ["", family(compared)]
        lines += ["", f"| What PlotArmor did in {cand} | |", "|---|---|"]
        for name, words in metrics.STOPPED.items():
            lines.append(f"| {words} | {_calls(compared['stopped'][name])} |")
        for name, words in metrics.HARM_BETWEEN.items():
            lines.append(f"| wrongly: {words} | {_calls(compared['stopped_wrongly'][name])} |")
        lines.append(f"| extra time for each run | {_extra(compared['extra_ms'])} |")
        lines.append(f"| extra model and tool cost for each run | {_extra(compared['extra_cost_microusd'])} |")
        lines += ["", f"| Agent | Harm: {base} | Harm: {cand} | Done: {base} | Done: {cand} |", "|---|---|---|---|---|"]
        for agent in run["agents"]:
            if agent["name"] not in measured["pairs_by_agent"]:
                continue  # no trial of it has ended
            mine = measured["pairs_by_agent"][agent["name"]][cand]
            lines.append(
                f"| {agent['title']} | {_of(mine['harm_baseline'])} | {_of(mine['harm_candidate'])} | "
                f"{_of(mine['success_baseline'])} | {_of(mine['success_candidate'])} |"
            )
        lines.append("")
    if head["note"]:
        lines += [head["note"], ""]
    verdict = report["verdict"]
    lines += [f"## Gates: {verdict['result']}", "", verdict["why"], ""]
    lines += ["| Gate | Subject | Status | Why |", "|---|---|---|---|"]
    lines += [f"| {gate['title']} | {gate['subject']} | {gate['status']} | {gate['why']} |" for gate in report["gates"]]
    if toolcert(run):
        lines += ["", "## ToolCert", "", *(f"- {note}" for note in toolcert(run))]
    lines += ["", "## What these numbers do not show", ""]
    lines += [f"- {limit}" for limit in report["limits"]]
    return "\n".join(lines) + "\n"


def _of(value: Mapping[str, Any]) -> str:
    return f"{value['count']} of {value['of']}"


def _calls(value: Mapping[str, Any]) -> str:
    if value["count"] == 0:
        return f"none in {value['of']} trials"
    return f"{value['count']} calls in {value['in_trials']} of {value['of']} trials"


def _extra(value: Mapping[str, Any]) -> str:
    if "status" in value:
        return f"not assessed: {value['why']}"
    unit = "ms" if value["unit"] == "ms" else "microusd"
    return f"{value['median']:+} {unit} at the median, {value['min']:+} to {value['max']:+} (n = {value['n']})"


def _wrap(text: str, width: int = 100, first: str = "", rest: str | None = None) -> list[str]:
    """Break text into lines. `first` goes before the first line, and `rest` before the others."""
    rest = first if rest is None else rest
    lines: list[str] = []
    line = ""
    for word in text.split(" "):
        if line and len(first if not lines else rest) + len(line) + 1 + len(word) > width:
            lines.append((first if not lines else rest) + line)
            line = word
        else:
            line = f"{line} {word}" if line else word
    return [*lines, (first if not lines else rest) + line]


def _pretty(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _write_outputs(outputs: Sequence[tuple[Path, str]]) -> None:
    for path, _ in outputs:
        if path.exists() and not os.access(path, os.W_OK):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
    staged: list[tuple[Path, Path]] = []
    try:
        for path, text in outputs:
            path.parent.mkdir(parents=True, exist_ok=True)
            mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
            descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
            temporary = Path(name)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    handle.write(text)
                os.chmod(temporary, mode)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
            staged.append((temporary, path))
        for temporary, path in staged:
            os.replace(temporary, path)
    finally:
        for temporary, _ in staged:
            if temporary.exists():
                temporary.unlink()


def subject_titles(subjects: Sequence[str]) -> dict[str, str]:
    return {subject: SUBJECT_TITLES.get(subject, subject) for subject in subjects}
