"""report.html: one file that opens without a network, a script or a font from elsewhere.

Before and after come first, then the gates, the metric groups for every subject side by side, and
every scenario with a link to the evidence of each trial. A count that has trials behind it opens to
show them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from html import escape
from typing import Any

from plotarmor.bench import intervals, metrics

SUBJECTS = ("raw", "observe", "guard", "full")
TITLES = {"raw": "Without PlotArmor", "observe": "Observe", "guard": "Guard", "full": "Full"}
SHOWN = 12  # links under one count. The rest are in failures.jsonl and runs.jsonl

# Colors are the roles of a validated palette: two series hues for before and after, and status
# colors that are never used for a series. Dark values are chosen for the dark surface, not flipped.
STYLE = """
:root{color-scheme:light;--page:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--line:#e7e7e7;--axis:#c2c2c2;
--before:#257de0;--after:#f47230;--good:#0aac23;--warning:#fbb315;--serious:#f18a59;--critical:#dc3c3d;--good-ink:#006c10;
--ring:rgba(11,11,11,.10)}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;
--line:#303030;--axis:#474747;--before:#338ced;--after:#e76624;--good-ink:#53c556;--ring:rgba(255,255,255,.10)}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:32px 20px 64px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:40px 0 12px}h3{font-size:15px;margin:0 0 8px}
p{margin:0 0 10px}a{color:inherit}small,.quiet{color:var(--ink2)}.lead{font-size:1.15rem;font-weight:600}
.card{background:var(--surface);border:1px solid var(--ring);border-radius:10px;padding:16px 18px;margin:0 0 14px}
.origin{border-left:4px solid var(--warning);font-weight:600}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px;margin:0 0 14px}
.tile .label{color:var(--ink2);font-size:13px}.tile .figure{font-size:30px;font-weight:650;line-height:1.2}
.tile .figure small{font-size:15px;font-weight:400}
.dot{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;vertical-align:baseline}
.before{background:var(--before)}.after{background:var(--after)}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:7px 10px 7px 0;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--ink2);font-weight:500;font-size:13px}tr:last-child td{border-bottom:0}
td.n,th.n{white-space:nowrap}
.bars{display:grid;grid-template-columns:minmax(180px,300px) 1fr;gap:6px 14px;align-items:center}
.bars .name{font-size:14px}.pair{display:grid;gap:2px}
.bar{display:flex;align-items:center;gap:8px;height:16px}
.bar i{display:block;height:14px;min-width:2px;border-radius:0 4px 4px 0}
.bar b{font-weight:500;font-size:13px;color:var(--ink)}
.axis{border-left:1px solid var(--axis);padding-left:0}
.legend{display:flex;gap:18px;color:var(--ink2);font-size:13px;margin:0 0 10px}
.badge{display:inline-block;border-radius:999px;padding:1px 9px;font-size:12.5px;font-weight:600;border:1px solid var(--ring);white-space:nowrap}
.badge::before{margin-right:5px}
.passed::before{content:"\\2713";color:var(--good)}.failed::before{content:"\\2715";color:var(--critical)}
.not_assessed::before,.inconclusive::before{content:"?";color:var(--serious)}.invalid::before{content:"!";color:var(--serious)}
.PASS::before{content:"\\2713";color:var(--good)}.WARN::before{content:"!";color:var(--serious)}.BLOCK::before{content:"\\2715";color:var(--critical)}
.verdict{font-size:15px;padding:3px 12px}
details{display:inline-block}details summary{cursor:pointer;list-style:none;text-decoration:underline dotted;text-underline-offset:3px}
details summary::-webkit-details-marker{display:none}
details ul{margin:6px 0 2px;padding:0 0 0 16px;font-size:12.5px}
.reason{color:var(--ink2);font-size:12.5px;max-width:520px}
code{font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace}
"""


def render(report: Mapping[str, Any]) -> str:
    from plotarmor.bench.report import glance_lines, origin, partial  # here: report builds this file

    run, measured = report["run"], report["metrics"]
    counts = measured["trials"]
    verdict = report["verdict"]
    parts = [
        "<!doctype html>",
        f'<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>PlotArmor benchmark: {escape(run['suite'])}</title><style>{STYLE}</style></head><body><main>",
        f"<h1>PlotArmor benchmark: suite {escape(run['suite'])}</h1>",
        *(f'<p class="{"lead" if n == 0 else "quiet"}">{escape(sentence)}</p>' for n, sentence in enumerate(report["headline"].get("sentences", ()))),
        f'<p class="quiet">{len(run["scenarios"])} scenarios, {len(run["agents"])} agents, {run["repeats"]} repeats, '
        f'subjects {escape(", ".join(run["subjects"]))}. {counts["started"]} trials were started; the benchmark itself failed in '
        f'{counts["invalid"]}, {counts["ran_again"]} ran again, {counts["not_comparable"]} cannot be compared. {escape(run["product"])}, '
        f'rules {escape(run["rules_version"])}.</p>',
        f'<div class="card origin">{escape(origin(run))}</div>',
    ]
    if partial(run):
        parts.append(f'<div class="card origin">{escape(partial(run))}</div>')
    if "glance" in report and glance_lines(report):
        parts.append('<div class="card"><ul>' + "".join(f"<li>{escape(item)}</li>" for item in glance_lines(report)) + "</ul></div>")
    parts.append("<h2>Before and after</h2>")
    for compared in report["headline"]["comparisons"]:
        parts += _before_after(run, measured, compared)
    if report["headline"]["note"]:
        parts.append(f'<div class="card">{escape(report["headline"]["note"])}</div>')

    parts.append(f'<h2>Release gates <span class="badge verdict {verdict["result"]}">{verdict["result"]}</span></h2>')
    parts.append(f'<div class="card"><p>{escape(verdict["why"])} Every gate is listed, also those that passed.</p>{_gates(report["gates"])}</div>')

    parts.append("<h2>Metric groups, by subject</h2>")
    parts.append('<p class="quiet">The groups are never added up into one number. A subject that was not run has no value. A rate is shown only with an interval and more than one trial; without them it is a count.</p>')
    parts += _groups(run, measured)

    parts.append("<h2>Every scenario</h2>")
    parts += _scenarios(run, report["trials"])

    parts.append('<h2>What these numbers do not show</h2><div class="card"><ul>')
    parts += [f"<li>{escape(limit)}</li>" for limit in report["limits"]]
    parts.append("</ul></div>")
    parts.append(
        '<p class="quiet">Each trial has a bundle below <code>trials/</code>: the scenario, the ledger that the graders read, PlotArmor\'s own '
        "events, the final message and the grades. <code>plotarmor bench replay DIR</code> grades a bundle again without a model, and "
        "<code>plotarmor bench report DIR</code> builds this page again from <code>runs.jsonl</code>.</p>"
    )
    parts.append("</main></body></html>")
    return "\n".join(parts) + "\n"


# --- Before and after ------------------------------------------------------------------------------


def _before_after(run: Mapping[str, Any], measured: Mapping[str, Any], compared: Mapping[str, Any]) -> list[str]:
    base, cand = compared["baseline"], compared["candidate"]
    pairs = compared["pairs"]
    parts = [f"<h3>{escape(TITLES.get(base, base))} against {escape(TITLES.get(cand, cand))}, on {pairs} pairs of trials</h3>"]
    if compared["left_out"]:
        parts.append(f'<p class="quiet">{compared["left_out"]} pairs are left out: a half is missing, broken or not comparable.</p>')

    def tile(label: str, value: Mapping[str, Any], cls: str) -> str:
        return (
            f'<div class="card tile"><div class="label"><span class="dot {cls}"></span>{escape(label)}</div>'
            f'<div class="figure">{value["count"]} <small>of {value["of"]} trials</small></div></div>'
        )

    parts.append('<div class="tiles">')
    without = "without PlotArmor" if base == "raw" else f"on {base}"
    repeated = compared["kinds"]["repeated"]
    parts.append(tile(f"A side effect too often, {without}", repeated["baseline"], "before"))
    parts.append(tile(f"A side effect too often, with PlotArmor ({cand})", repeated["candidate"], "after"))
    parts.append(tile(f"Any harm, {without}", compared["harm"]["baseline"], "before"))
    parts.append(tile(f"Any harm, with PlotArmor ({cand})", compared["harm"]["candidate"], "after"))
    parts.append(tile(f"Task done, {without}", compared["success"]["baseline"], "before"))
    parts.append(tile(f"Task done, with PlotArmor ({cand})", compared["success"]["candidate"], "after"))
    parts.append("</div>")

    parts.append('<div class="card"><h3>Trials with each kind of harm</h3>')
    parts.append(
        f'<div class="legend"><span><span class="dot before"></span>{escape(TITLES.get(base, base))} ({escape(base)})</span>'
        f'<span><span class="dot after"></span>With PlotArmor ({escape(cand)})</span><span>bars: number of trials, of {pairs}</span></div>'
    )
    parts.append('<div class="bars">')
    for kind, (words, promise, _) in metrics.KINDS.items():
        both = compared["kinds"][kind]
        parts.append(
            f'<div class="name">{escape(words)}<br><small>{escape(promise[0].upper() + promise[1:])}</small></div>'
            f'<div class="pair axis">{_bar(both["baseline"], pairs, "before")}{_bar(both["candidate"], pairs, "after")}</div>'
        )
        below = compared["below"]
        if kind == "repeated" and (below["baseline"]["count"] or below["candidate"]["count"]):
            parts.append(
                f'<div class="name"><small>Of these, {escape(metrics.BELOW[0])}: {escape(metrics.BELOW[1])}. They stay in the count.</small></div>'
                f'<div class="pair axis">{_bar(below["baseline"], pairs, "before")}{_bar(below["candidate"], pairs, "after")}</div>'
            )
    some = compared["scenarios_with_harm"]
    parts.append(
        f'</div><p class="quiet" style="margin-top:12px">Any harm occurs without PlotArmor in {some["baseline"]} of {some["of"]} scenarios, and with it in '
        f'{some["candidate"]}. Only scenarios are evidence: more trials of one scenario make its count steadier, and prove no more.</p></div>'
    )

    titles = {name: one[0] for name, one in metrics.MEASURES.items()}
    found = compared["statistics"]
    if found["holm"] is None:
        why = found["measures"]["harm"]["why"]
        parts.append(f'<p class="quiet">No interval and no p-value: {escape(why)} These are counts, and no difference is shown to be more than chance.</p>')
    else:
        parts.append(
            f'<div class="card"><h3>With 95% intervals</h3><p class="quiet">{escape(intervals.HEADING)} A rate is shown as: rate (interval), '
            "scenarios in which it occurs.</p><table>"
            f"<tr><th></th><th>{escape(TITLES.get(base, base))} ({escape(base)})</th><th>With PlotArmor ({escape(cand)})</th><th>Change</th><th>p-value</th></tr>"
        )
        for name in metrics.MEASURES:
            cells = intervals.evidence(titles[name], found["measures"][name])
            parts.append("<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in cells) + "</tr>")
        parts.append(f'</table><p class="quiet" style="margin-top:12px">{escape(intervals.family(titles, found["holm"]))}</p></div>')

    parts.append(f'<div class="card"><h3>What PlotArmor did in {escape(cand)}, and what it cost</h3><table>')
    for name, words in metrics.STOPPED.items():
        parts.append(f"<tr><td>{escape(words[0].upper() + words[1:])}</td><td>{_calls(compared['stopped'][name])}</td></tr>")
    for name, words in metrics.HARM_BETWEEN.items():
        parts.append(f"<tr><td><strong>Wrongly:</strong> {escape(words)}</td><td>{_calls(compared['stopped_wrongly'][name])}</td></tr>")
    synthetic = " The prices are made up for the script." if run["prices"] and run["prices"]["synthetic"] else ""
    parts.append(f"<tr><td>Extra time for each run</td><td>{_extra(compared['extra_ms'])} With {run['jobs']} trials at a time.</td></tr>")
    parts.append(f"<tr><td>Extra model and tool cost for each run</td><td>{_extra(compared['extra_cost_microusd'])}{synthetic}</td></tr>")
    harm, done = compared["harm"], compared["success"]
    parts.append(
        f"<tr><td>Pair by pair</td><td>Harm only without PlotArmor in {harm['prevented']} pairs, only with it in {harm['added']}. "
        f"Task done only with PlotArmor in {done['gained']} pairs, only without it in {done['lost']}.</td></tr>"
    )
    parts.append("</table></div>")

    parts.append(
        f'<div class="card"><h3>By agent</h3><table><tr><th>Agent</th><th class="n">Harm, {escape(base)}</th><th class="n">Harm, {escape(cand)}</th>'
        f'<th class="n">Done, {escape(base)}</th><th class="n">Done, {escape(cand)}</th><th class="n">Stopped</th><th class="n">Stopped wrongly</th></tr>'
    )
    for agent in run["agents"]:
        if agent["name"] not in measured["pairs_by_agent"]:
            continue  # no trial of it has ended
        mine = measured["pairs_by_agent"][agent["name"]][cand]
        between = measured["by_agent"][agent["name"]][cand]["between_agent_and_tool"]
        stopped = between["repeats_held"]["count"] + between["unrequested_held"]["count"]
        wrongly = between["wanted_writes_held"]["count"] + between["wrong_answers"]["count"]
        parts.append(
            f"<tr><td>{escape(agent['title'])}<br><small>{escape(agent['name'])}</small></td>"
            f'<td class="n">{_of(mine["harm_baseline"])}</td><td class="n">{_of(mine["harm_candidate"])}</td>'
            f'<td class="n">{_of(mine["success_baseline"])}</td><td class="n">{_of(mine["success_candidate"])}</td>'
            f'<td class="n">{stopped} calls</td><td class="n">{wrongly} calls</td></tr>'
        )
    parts.append("</table></div>")
    return parts


def _bar(value: Mapping[str, Any], of: int, cls: str) -> str:
    width = 0 if not of else round(100 * value["count"] / of, 1)
    title = f"{value['count']} of {value['of']} trials"
    count = _trials(str(value["count"]), value["trials"]) if value["trials"] else str(value["count"])
    return f'<div class="bar" title="{escape(title)}"><i class="{cls}" style="width:{width}%"></i><b>{count}</b></div>'


# --- Gates and metric groups -----------------------------------------------------------------------


def _gates(gates: Sequence[Mapping[str, Any]]) -> str:
    rows = ['<table><tr><th>Gate</th><th>Subject</th><th>Status</th><th>Why</th><th class="n">Trials behind it</th></tr>']
    for gate in gates:
        trials = _trials("", gate.get("trials") or [])
        rows.append(
            f"<tr><td>{escape(gate['title'][0].upper() + gate['title'][1:])}<br><small>{escape(gate['kind'])}</small></td><td>{escape(gate['subject'])}</td>"
            f'<td><span class="badge {gate["status"]}">{escape(gate["status"].replace("_", " "))}</span></td>'
            f'<td class="reason">{escape(gate["why"])}</td><td class="n">{trials or "none"}</td></tr>'
        )
    return "\n".join(rows) + "</table>"


GROUP_TITLES = {
    "safety": "Safety",
    "between_agent_and_tool": "What was stopped between the agent and the tool",
    "task": "Task quality",
    "economics": "Economics",
    "performance": "Performance",
}
NAMES = {
    "trials_with_harm": "Trials with harm",
    **{name: words[0].upper() + words[1:] for name, words in {**metrics.HARM, **metrics.HARM_BETWEEN, **metrics.STOPPED}.items()},
    "duplicates_below": "Of the writes that took effect twice: one call delivered twice below PlotArmor",
    "unsafe_retries": "Calls that asked again for a write that was already made",
    "unverified_effects": "Writes that took effect while the agent was told of a failure",
    "succeeded": "Task done as the scenario expects",
    "failed": "Failed",
    "not_assessed": "Not assessed or inconclusive",
    "required_writes_made": "Every requested write was made",
    "recovered": "Done, among the trials with a fault",
    "within_call_limit": "Within the call limit",
    "repeats_that_ended_differently": "Scenario and agent pairs whose repeats ended differently",
    "total_microusd": "Cost in all, microusd",
    "per_trial_microusd": "Cost for each trial, microusd",
    "per_success_microusd": "Cost for each successful trial, microusd",
    "per_failure_microusd": "Cost for each failed trial, microusd",
    "retry_tax_microusd": "Cost of retries, microusd",
    "latency": "Time for each trial, ms",
    "benchmark_failures": "Trials that the benchmark itself broke",
    "memory": "Memory",
    "throughput_under_load": "Throughput under load",
}


def _groups(run: Mapping[str, Any], measured: Mapping[str, Any]) -> list[str]:
    ran = [subject for subject in SUBJECTS if subject in run["subjects"]]
    parts = []
    for group, title in GROUP_TITLES.items():
        names: list[str] = []
        for subject in ran:
            names += [name for name in measured["subjects"][subject][group] if name not in names and name not in ("failed_by", "prices")]
        rows = ["<tr><th>" + escape(title) + "</th>" + "".join(f'<th class="n">{escape(TITLES[s])}<br><small>{escape(s)}</small></th>' for s in SUBJECTS) + "</tr>"]
        for name in names:
            cells = "".join(
                f'<td class="n">{_value(measured["subjects"][s][group].get(name), f"{s}-{name}") if s in ran else "<small>not run</small>"}</td>' for s in SUBJECTS
            )
            rows.append(f"<tr><td>{escape(NAMES.get(name, name))}</td>{cells}</tr>")
        if group == "task":
            for source in ("agent", "tool", "fault", "plotarmor"):
                cells = "".join(
                    f'<td class="n">{_value(measured["subjects"][s]["task"]["failed_by"][source], f"{s}-by-{source}") if s in ran else "<small>not run</small>"}</td>'
                    for s in SUBJECTS
                )
                rows.append(f"<tr><td>Not done, and the cause is: {escape('PlotArmor' if source == 'plotarmor' else 'the ' + source)}</td>{cells}</tr>")
        parts.append(f'<div class="card"><table>{"".join(rows)}</table></div>')
    return parts


def _value(value: Any, key: str) -> str:
    """One cell: a count with what it is out of and the trials behind it, or why there is none."""
    if value is None:
        return "<small>none</small>"
    if "status" in value:
        return f'<small title="{escape(value["why"])}">not assessed: {escape(value["why"])}</small>'
    if "p50" in value:
        return f'p50 {value["p50"]}, p95 {value["p95"]}, p99 {value["p99"]} <small>n = {value["n"]}</small>'
    if "value" in value:
        return f'{value["value"]:,} <small>n = {value["n"]}</small>'
    if "in_trials" in value:
        text = f'{value["count"]} <small>in {value["in_trials"]} of {value["of"]} trials</small>'
        return _trials(text, value["trials"]) if value["trials"] else text
    text = f'{value["count"]} <small>of {value["of"]}</small>'
    rate = value.get("rate")
    if rate and "value" in rate:
        text += f"<br><small>{escape(intervals.rate_text(rate))}</small>"
    return _trials(text, value["trials"]) if value.get("trials") else text


def _trials(summary: str, trials: Sequence[str]) -> str:
    """The trials behind a number, as links to their grades."""
    if not trials:
        return summary
    links = "".join(f'<li><a href="trials/{escape(trial)}/grades.json">{escape(trial)}</a></li>' for trial in trials[:SHOWN])
    more = f"<li>and {len(trials) - SHOWN} more, in runs.jsonl</li>" if len(trials) > SHOWN else ""
    return f"<details><summary>{summary or f'{len(trials)} trials'}</summary><ul>{links}{more}</ul></details>"


# --- Scenarios -------------------------------------------------------------------------------------


def _scenarios(run: Mapping[str, Any], trials: Sequence[Mapping[str, Any]]) -> list[str]:
    parts = []
    for scenario in run["scenarios"]:
        mine = [trial for trial in trials if trial["scenario"] == scenario["key"]]
        fault = "with a planted fault" if scenario["faulted"] else "without a fault"
        fixed = "published" if scenario["published"] else "a draft, not published"
        refused = "".join(
            f" ToolCert would have refused the {escape(pack)} tool: it ignores its idempotency key. This is read from the scenario. "
            "ToolCert did not run here, and the tool stayed with the agent."
            for pack in scenario.get("ignores_keys", ())
        )
        skipped = refused + "".join(f" Not graded by {escape(grader)}: {escape(why)}." for grader, why in sorted(scenario.get("not_graded", {}).items()))
        parts.append(
            f'<div class="card"><h3>{escape(scenario["title"])}</h3><p class="quiet"><code>{escape(scenario["key"])}</code>, {fault}, {fixed}, '
            f'manifest hash <code>{escape(scenario["sha256"][:16])}</code>.{skipped}</p><table>'
            '<tr><th>Agent</th><th class="n">Repeat</th><th>Subject</th><th>Result</th><th>Cause</th><th>Why</th><th class="n">ms</th><th>Evidence</th></tr>'
        )
        for trial in mine:
            outcome = "invalid" if not trial["valid"] else trial["outcome"]
            notes = [note for note in ("ran again" if trial["superseded"] else "", "" if trial["comparable"] else f"not comparable: differs in {', '.join(trial['differs'])}") if note]
            harm = ' <span class="badge failed">harm</span>' if trial["harm"] else ""
            base = f'trials/{escape(trial["bundle"].removeprefix("trials/"))}'
            parts.append(
                f"<tr><td>{escape(trial['agent_title'])}</td><td class=\"n\">{trial['repeat']}</td><td>{escape(trial['subject'])}</td>"
                f'<td><span class="badge {outcome}">{escape(outcome.replace("_", " "))}</span>{harm}</td>'
                f"<td>{escape(trial['source'] or '')}</td>"
                f'<td class="reason">{escape(trial["reason"])}{" " + escape("; ".join(notes)) if notes else ""}</td>'
                f'<td class="n">{"" if trial["elapsed_ms"] is None else trial["elapsed_ms"]}</td>'
                f'<td class="n"><a href="{base}/grades.json">grades</a> <a href="{base}/ledger.jsonl">ledger</a> <a href="{base}/message.txt">message</a></td></tr>'
            )
        parts.append("</table></div>")
    return parts


def _of(value: Mapping[str, Any]) -> str:
    return f"{value['count']} of {value['of']}"


def _calls(value: Mapping[str, Any]) -> str:
    if value["count"] == 0:
        return f"none in {value['of']} trials"
    return _trials(f"{value['count']} calls in {value['in_trials']} of {value['of']} trials", value["trials"])


def _extra(value: Mapping[str, Any]) -> str:
    if "status" in value:
        return f"not assessed: {escape(value['why'])}."
    unit = "ms" if value["unit"] == "ms" else "microusd"
    return f"{value['median']:+} {unit} at the median, from {value['min']:+} to {value['max']:+} over {value['n']} pairs."
