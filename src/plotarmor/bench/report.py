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

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from plotarmor.bench import gates, html, intervals, metrics

SCHEMA = "plotarmor.bench-report/v1"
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


def read_records(out: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines() if line]


def build(out: Path) -> dict[str, Any]:
    """Write every derived file of the run in `out` again, and return the report."""
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    records = read_records(out)
    subjects = list(manifest["subjects"])
    measured = metrics.compute(records, subjects)
    judged = gates.apply(measured, records, subjects, manifest["suite"], manifest["numbers_from"])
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
    (out / "replay").mkdir(exist_ok=True)
    _write(out / "metrics.json", _pretty(measured))
    _write(out / "failures.jsonl", "".join(json.dumps(failure, sort_keys=True) + "\n" for failure in failures))
    _write(out / "replay" / "index.json", _pretty(replay))
    _write(out / "report.json", _pretty(report))
    _write(out / "report.md", markdown(report))
    _write(out / "report.html", html.render(report))
    return report


def _row(record: Mapping[str, Any]) -> dict[str, Any]:
    keep = ("trial_id", "bundle", "scenario", "scenario_title", "agent", "agent_title", "subject", "repeat", "outcome", "graders", "source", "reason", "failed_rules", "elapsed_ms", "cost_microusd", "valid", "superseded", "comparable", "differs")
    return {**{key: record[key] for key in keep}, "harm": metrics.harmed(record)}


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
    who = {"scripted": "Scripted agents, not a model", "replay": "Recorded answers of a model", "model": "A real model"}[manifest["numbers_from"]]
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
    return f"Numbers from a REAL model ({name}). Every answer is recorded in the bundles."


def partial(manifest: Mapping[str, Any]) -> str:
    if not manifest.get("stopped"):
        return ""
    return f"PARTIAL RUN: {manifest['stopped']} Only the trials that ended before that are counted."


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
        lines.append(f"The benchmark itself failed in {counts['invalid']} trials, {counts['ran_again']} ran again, {counts['not_comparable']} cannot be compared.")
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
        f"The benchmark itself failed in {counts['invalid']}, and {counts['not_comparable']} cannot be compared.",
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


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def subject_titles(subjects: Sequence[str]) -> dict[str, str]:
    return {subject: SUBJECT_TITLES.get(subject, subject) for subject in subjects}
