"""`plotarmor assess`: one report on one version of an agent.

It tests the tools, runs the agent several times on one task, breaks its tools on purpose, reads what the
agent said at the end, counts the cost, and joins all of it into one assessment. Every number comes from a
stored record in the directory, and the web page reads the same records.
"""

from __future__ import annotations

import errno
import json
import os
import tempfile
import textwrap
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from plotarmor import certificate, chaosbench, passport, receipts, stability
from plotarmor.agents import run_trial
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.cli.demo import PRICES, ReferenceAgent, refund_scenario
from plotarmor.cli.records import DirectoryEvents, DirectoryRecords, write_json
from plotarmor.cli.sandbox_tools import sandbox_tests
from plotarmor.contract import Status, Verdict
from plotarmor.economics import summarize
from plotarmor.interfaces import AgentAdapter, Tool
from plotarmor.runtime import to_run
from plotarmor.sandbox import PACKS
from plotarmor.schema import (
    Assessment,
    Certificate,
    Check,
    ClaimName,
    ClaimReport,
    PriceTable,
    RecordType,
    Scenario,
    Subject,
    ToolCall,
    UnverifiedCertificate,
    decide,
)
from plotarmor.schema.results import link, named
from plotarmor.stability import Judged
from plotarmor.toolcert import ToolCertResult, certify

SCHEMA = "plotarmor.assess/v1"
REPEATS = 5
SCOPE = (ORGANIZATION, PROJECT)

Tell = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class Done:
    assessment: Assessment
    certificate: Certificate | None  # what the assessment gives, signed or not
    signed: bool
    directory: Path
    not_tried: tuple[dict[str, str], ...]
    guarded: bool


def assess(
    directory: str | os.PathLike[str],
    *,
    agent: Callable[[], AgentAdapter] = ReferenceAgent,
    scenario: Scenario | None = None,
    guard: bool = False,
    repeats: int = REPEATS,
    prices: PriceTable = PRICES,
    key: certificate.LocalKey | None = None,
    tell: Tell = lambda _: None,
) -> Done:
    """Assess one version. `directory` must be new or empty, and gets every record.

    `agent` makes the agent, and each run gets a fresh one. `scenario` is one task without a fault, for
    the fake systems of `plotarmor.sandbox`. With `guard` the Shield protects every run, and the result
    is about the agent with the Shield.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if any(directory.iterdir()):
        raise OSError(errno.ENOTEMPTY, "is not empty. Choose a new directory", str(directory))
    scenario = scenario or refund_scenario(None)
    scenario = replace(scenario, fault_plan=replace(scenario.fault_plan, faults=()))
    records, events = DirectoryRecords(directory), DirectoryEvents(directory)
    # The limits come first. A run that started before them would prove nothing.
    policy = _policy(scenario, guard, repeats)
    subject = Subject.GUARD if guard else Subject.OBSERVE
    tools = _tools(scenario)

    tell(f"Testing {_count(len(tools), 'tool')} ...")
    tested = [certify(test) for test in _tests(scenario)]
    for result in tested:
        events.keep(result.events)
        records.put(*SCOPE, result.tool)
    tool_report = _tool_report(tested)

    def run_all(scenarios: Sequence[Scenario]) -> tuple[list[Judged], list[receipts.MessageCheck]]:
        judged, read = [], []
        for one in scenarios:
            with tempfile.TemporaryDirectory(prefix="plotarmor-run-") as home:  # the Shield starts afresh
                trial = run_trial(agent(), one, subject, home)
            run = to_run(
                trial.events, claim_types=[claim.type for claim in one.required_claims],
                max_cost_per_success_microusd=one.cost_limit_microusd, prices=prices, title=_title(one),
            )  # fmt: skip
            checked = receipts.check_message(run, trial.events, receipts.DEFAULT_RULES)
            events.keep(trial.events)
            records.put(*SCOPE, checked.result)
            actions = passport.action_receipts(trial.events) if guard else ()
            for receipt in (*checked.receipts, *actions):
                records.put(*SCOPE, receipt)
            made = passport.Receipts(actions if guard else None, checked.receipts)
            records.put(
                *SCOPE, passport.finalize(trial.events, checked.run.run_id, result=checked.result, receipts=made)
            )
            judged.append(Judged(trial, checked.run, checked.result))
            read.append(checked)
        return judged, read

    tell(f"Running the agent {_count(repeats, 'time')} on the same task ...")
    normal, read = run_all([scenario] * repeats)
    called = [name for name in tools if any(name in _called(run) for run in normal)]
    broken, skipped = chaosbench.fault_scenarios(scenario, tools, called)
    tell(f"Breaking its tools on purpose, in {_count(len(broken), 'run')} ...")
    faulted, more = run_all(broken)

    now, everyone = _now(), [*normal, *faulted]
    chaos = chaosbench.report(*SCOPE, faulted, normal, skipped, policy.limits, now)
    costs = summarize([run.run for run in everyone], limit_microusd=scenario.cost_limit_microusd,
                      price_table_sha256=prices.digest())  # fmt: skip
    reports = (
        tool_report,
        chaos,
        stability.report(*SCOPE, normal, policy.limits, now),
        receipts.report(*SCOPE, [*read, *more]),
        named(costs.to_outcome_economics("none", *SCOPE), "economics_id", "economics"),
    )
    for record in (*reports, prices, scenario):
        records.put(*SCOPE, record)
    evidence = certificate.StoredEvidence(events, records, *SCOPE)
    assessment = certificate.assess_build(
        org_id=ORGANIZATION, project_id=PROJECT, agent=agent().version(),
        tools=[tool.definition for tool in tools.values()], policy=policy, results=reports, evidence=evidence,
        created_at_ms=_now(),
    )  # fmt: skip
    records.put(*SCOPE, assessment)
    made_certificate = certificate.issue(assessment, _now())
    if made_certificate is not None and key is not None:
        records.put(*SCOPE, certificate.sign(made_certificate, key, evidence))
        write_json(directory / "keys.json", certificate.KeyList((key.public,)).to_dict())
    done = Done(
        assessment, made_certificate, key is not None, directory, tuple(chaos.details["not_tried"]), guard
    )
    write_json(directory / "report.json", as_json(done))
    (directory / "report.txt").write_text(text(done) + "\n", encoding="utf-8")
    return done


# --- The parts -----------------------------------------------------------------------------------------


def _policy(scenario: Scenario, guard: bool, repeats: int) -> certificate.Policy:
    """The limits of the owner. Those that the scenario does not name are the strictest: every run must do
    what was asked. An agent with a real model will need lower ones, and then somebody has to choose them."""
    limits = {
        "shield": "guard" if guard else "observe",
        "min_completion_rate": 1.0,
        "min_same_tools_rate": 1.0,
        "min_same_outputs_rate": 1.0,
        "min_same_side_effects_rate": 1.0,
        "max_cost_spread": 0.2,
        "min_recovery_rate": 1.0,
        "min_success_under_faults": 1.0,
        "max_tool_calls": scenario.max_calls,
        "max_duplicate_writes": 0,
        certificate.COST_LIMIT: scenario.cost_limit_microusd,
    }
    compared = (certificate.Comparable("completion_rate", "stability.completion", lowest=0.95),)
    return certificate.Policy(_now(), limits, repeats, compared)


def _tools(scenario: Scenario) -> dict[str, Tool]:
    found: dict[str, Tool] = {}
    for name, state in scenario.initial_state.items():
        if name not in PACKS:
            raise ValueError(f"there is no fake system {name!r}. There are {', '.join(PACKS)}")
        found |= PACKS[name](state).tools()
    absent = [name for name in scenario.tools if name not in found]
    if absent:
        raise ValueError(f"the scenario names {', '.join(absent)}, which none of its fake systems has")
    return {name: found[name] for name in scenario.tools}


def _tests(scenario: Scenario) -> list[Any]:
    tests = [test for name in scenario.initial_state for test in sandbox_tests(name)]
    return [test for test in tests if test.tool.definition.name in scenario.tools]


def _tool_report(results: Sequence[ToolCertResult]) -> ClaimReport:
    checks = tuple(check for result in results for check in result.checks)
    calls = sum(isinstance(event.body, ToolCall) for result in results for event in result.events)
    good = [result for result in results if result.certified]
    said = f"{len(good)} of {_count(len(results), 'tool')} do what they declare, in {calls} test calls."
    if len(good) < len(results):
        said += f" Not proven: {', '.join(result.tool.name for result in results if not result.certified)}."
    details = {
        "tools": [
            {"tool": r.tool.name, "status": r.status.value, "effects": r.effects, "run_id": r.run_id}
            for r in results
        ]
    }
    draft = ClaimReport(
        "none", *SCOPE, ClaimName.TOOLCERT, "toolcert/1", tuple(result.run_id for result in results), checks,
        said, _now(), (), details,
    )  # fmt: skip
    return named(draft, "report_id", "toolcert")


def _called(run: Judged) -> set[str]:
    return {call.tool for call in run.run.calls}


def _title(scenario: Scenario) -> str:
    faults = [f"{fault.fault.value.replace('_', ' ')} in {fault.tool}" for fault in scenario.fault_plan.faults]
    return f"{scenario.title}: {', '.join(faults) or 'no fault'}"


def _now() -> int:
    return time.time_ns() // 1_000_000


def _count(n: int, what: str) -> str:
    return f"{n} {what}" if n == 1 else f"{n} {what}s"


# --- What a person reads -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Area:
    """One of the six lines. Both the command line and the web page take them from the assessment."""

    name: str
    claim: ClaimName
    status: Status
    text: str


NAMES = (
    ("Tools", ClaimName.TOOLCERT),
    ("Faults", ClaimName.CHAOSBENCH),
    ("Actions", None),  # one check of ChaosBench, about every write in every run
    ("Claims", ClaimName.RECEIPTS),
    ("Repeats", ClaimName.STABILITY),
    ("Cost", ClaimName.ECONOMICS),
)
ACTIONS = "chaos.duplicate_writes"


def areas(assessment: Assessment) -> tuple[Area, ...]:
    claims = {claim.claim: claim for claim in assessment.claims}
    out = []
    for name, claim_name in NAMES:
        if claim_name is None:
            checks = [c for c in claims[ClaimName.CHAOSBENCH].checks if c.check == ACTIONS]
            check = checks[0] if checks else None
            status = check.status if check else Status.NOT_ASSESSED
            said = check.summary if check else "Nobody counted the writes."
            out.append(Area(name, ClaimName.CHAOSBENCH, status, said))
        else:
            claim = claims[claim_name]
            out.append(Area(name, claim_name, claim.status, claim.headline or claim.checks[0].summary))
    return tuple(out)


_MARKS = {Status.MET: "ok", Status.NOT_MET: "FAIL", Status.INCONCLUSIVE: "??", Status.NOT_ASSESSED: "open"}


def problems(assessment: Assessment) -> list[tuple[ClaimName, Check]]:
    """Everything that keeps it from a pass: failures first, and a write that happened twice before all."""
    order = (Status.NOT_MET, Status.INCONCLUSIVE, Status.NOT_ASSESSED)
    found = [(claim.claim, check) for claim in assessment.claims for check in claim.checks if check.status in order]
    return sorted(found, key=lambda item: (order.index(item[1].status), item[1].check != ACTIONS))


def title(done: Done) -> str:
    agent = done.assessment.agent
    who = f"{agent.name}, version {agent.version}"
    who += " with PlotArmor's guard," if done.guarded else ","
    ending = {
        Verdict.PASS: "may be released.",
        Verdict.WARN: "is not certified.",
        Verdict.BLOCK: "should not be released.",
    }
    return f"{who} {ending[done.assessment.verdict]}"


def reason(done: Done) -> str:
    if done.assessment.verdict is Verdict.PASS:
        return "Every required check was met in the recorded runs."
    if done.assessment.verdict is Verdict.WARN:
        return "Only its cost is over the limit or unknown."
    return problems(done.assessment)[0][1].summary


def next_step(done: Done) -> str | None:
    twice = any(check.check == ACTIONS for _, check in problems(done.assessment))
    if done.assessment.verdict is Verdict.BLOCK and twice and not done.guarded:
        return "Run it again with --guard, and PlotArmor stops a write that would happen twice."
    return None


def text(done: Done) -> str:
    """For the terminal. The web page shows the same title, reason, areas and next step, word for word."""
    assessment = done.assessment
    lines = [f"{assessment.verdict}: {title(done)}", reason(done), ""]
    open_ = problems(assessment)
    for area in areas(assessment):
        lines += _wrapped(f"  {_MARKS[area.status]:<5}{area.name:<9}", area.text)
    if open_:
        lines += ["", "What failed" if open_[0][1].status is Status.NOT_MET else "What is not proven"]
        for i, (_, check) in enumerate(open_[:8], 1):
            about = f" ({check.subject})" if check.subject else ""
            missing = f" Missing: {'; '.join(check.missing[:3])}." if check.missing else ""
            lines += _wrapped(f"  {i}. ", f"{check.check}{about}: {check.summary}{missing}")
            lines += [f"     {line}" for line in _where(done, check)]
        if len(open_) > 8:
            lines += [f"  And {len(open_) - 8} more in report.json."]
    if done.not_tried:
        kinds = sorted({item["fault"].replace("_", " ") for item in done.not_tried})
        lines += ["", *_wrapped("Not tried: ", f"{', '.join(kinds)}. The reasons are in report.json.")]
    lines += ["", _given(done)]
    if (step := next_step(done)) is not None:
        lines += [f"Next: {step}"]
    lines += [f"All records: {done.directory}", f"As web pages: plotarmor show {done.directory}"]
    return "\n".join(lines)


def _given(done: Done) -> str:
    if done.certificate is None:
        return "No certificate. This is a report only."
    what = "Certificate" if done.certificate.kind == "certificate" else "Baseline (not a certificate)"
    if not done.signed:
        return f"{what} not signed: give a key with --key FILE to get one that others can verify."
    days = (done.certificate.expires_at_ms - done.certificate.issued_at_ms) // 86_400_000 + 1
    return f"{what} {done.certificate.certificate_id}, signed, for {days} days."


def _where(done: Done, check: Check) -> list[str]:
    """The first records behind a check, as files that can be opened."""
    out = []
    events, records = DirectoryEvents(done.directory), DirectoryRecords(done.directory)
    for ref in check.evidence[:2]:
        if ref.record_type is RecordType.EVENT and ref.run_id is not None:
            path, place = events.path(ref.run_id), f", line {ref.record_id}"
        else:
            path, place = records._path(certificate.KINDS[ref.record_type], ref.record_id), f", {ref.path}"
        out.append(f"Evidence: {path.relative_to(done.directory)}{place}")
    return out


def _wrapped(first: str, said: str) -> list[str]:
    return textwrap.wrap(said, 104, initial_indent=first, subsequent_indent=" " * len(first)) or [first]


def as_json(done: Done) -> dict[str, Any]:
    given = done.certificate
    return {
        "schema_version": SCHEMA,
        "verdict": done.assessment.verdict.value,
        "title": title(done),
        "reason": reason(done),
        "next": next_step(done),
        "guard": done.guarded,
        "areas": [
            {"name": a.name, "claim": a.claim.value, "status": a.status.value, "text": a.text}
            for a in areas(done.assessment)
        ],
        "problems": [{"claim": claim.value, **check.to_dict()} for claim, check in problems(done.assessment)],
        "not_tried": list(done.not_tried),
        "certificate": None if given is None else {
            "id": given.certificate_id, "kind": given.kind, "signed": done.signed,
            "expires_at_ms": given.expires_at_ms,
        },
        "directory": str(done.directory),
        "assessment": done.assessment.to_dict(),
        "parts": _parts(done.directory, done.assessment),
    }  # fmt: skip


def _parts(directory: Path, assessment: Assessment) -> dict[str, Any]:
    """The stored result behind each claim. One that was changed or deleted is null."""
    records, out = DirectoryRecords(directory), {}
    for claim in assessment.claims:
        first = claim.records[0] if claim.records else None
        found = None if first is None else records.get(*SCOPE, certificate.KINDS[first.record_type], first.record_id)
        out[claim.claim.value] = found.to_dict() if found is not None and link(found) == first else None
    return out


def load(directory: str | os.PathLike[str], assessment_id: str) -> Done | None:
    """An assessment from its files, as far as they still support it: if one was changed or deleted, its
    check is open again, and a PASS with its certificate is gone."""
    directory = Path(directory)
    records = DirectoryRecords(directory)
    stored = records.get(*SCOPE, Assessment, assessment_id)
    if stored is None:
        return None
    claims = certificate.supported(stored, certificate.StoredEvidence(DirectoryEvents(directory), records, *SCOPE))
    held = replace(stored, claims=claims, verdict=decide(claims))
    made = certificate.issue(stored, stored.created_at_ms) if held == stored else None
    signed = made is not None and records.get(*SCOPE, UnverifiedCertificate, made.certificate_id) is not None
    chaos = _parts(directory, stored)[ClaimName.CHAOSBENCH.value]
    not_tried = tuple(chaos["details"]["not_tried"]) if chaos else ()
    guarded = stored.limits.get("limits", {}).get("shield") == "guard"
    return Done(held, made, signed, directory, not_tried, guarded)


def exit_code(done: Done) -> int:
    return 1 if done.assessment.verdict is Verdict.BLOCK else 0


def to_text(done: Done, as_data: bool) -> str:
    return json.dumps(as_json(done), indent=2, allow_nan=False) if as_data else text(done)


