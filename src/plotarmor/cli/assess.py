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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from plotarmor import certificate, chaosbench, passport, receipts, stability
from plotarmor.agents import Trial, run_trial
from plotarmor.agents.trial import ORGANIZATION, PROJECT
from plotarmor.bench.sandbox_tools import sandbox_tests
from plotarmor.cli.demo import ReferenceAgent, command, refund_scenario
from plotarmor.cli.records import (
    DirectoryEvents,
    DirectoryEvidence,
    DirectoryRecords,
    Unreadable,
    scope_for,
    write_json,
)
from plotarmor.cli.tasks import TASK_PRICES
from plotarmor.contract import Status, Verdict, loads
from plotarmor.economics import summarize
from plotarmor.interfaces import AgentAdapter, Tool
from plotarmor.runtime import to_run
from plotarmor.sandbox import PACKS
from plotarmor.schema import (
    AgentVersion,
    Assessment,
    Certificate,
    Check,
    ClaimName,
    ClaimReport,
    ContractError,
    FaultKind,
    FaultPlan,
    Passport,
    PriceTable,
    Record,
    RecordType,
    Revocation,
    Scenario,
    Subject,
    ToolCall,
    UnverifiedCertificate,
    Verification,
    VerificationState,
    combine,
    decide,
)
from plotarmor.schema.results import link, named
from plotarmor.stability import Judged
from plotarmor.toolcert import ToolCertResult, certify

SCHEMA = "plotarmor.assess/v1"
REPEATS = 5
SCOPE = (ORGANIZATION, PROJECT)

TOOL_TESTER = "toolcert"  # the agent that ToolCert names in the runs of its tests

Tell = Callable[[str], None]


class Watch(Protocol):
    """Told which runs come next, and about each one when it starts and when it ends. It changes nothing."""

    def begins(self, plans: Sequence[FaultPlan]) -> None: ...
    def starts(self, plan: FaultPlan) -> None: ...
    def ends(self, plan: FaultPlan, one: Judged) -> None: ...


@dataclass(frozen=True, slots=True)
class Done:
    assessment: Assessment
    certificate: Certificate | None  # what the assessment gives, signed or not
    verification: Verification | None  # of the signed certificate. None: nothing was signed
    directory: Path
    not_tried: tuple[dict[str, str], ...]
    guarded: bool
    mode_source: str
    to_add: tuple[dict[str, str], ...] = ()  # what the owner can write to close what is open
    delivered_twice: tuple[str, ...] = ()  # tools that wrote twice because one call reached them twice

    @property
    def signed(self) -> bool:
        """Only a signature that was checked just now counts."""
        return self.verification is not None and self.verification.usable


class Job(Protocol):
    """What is assessed: an agent on one task, and the tools that it uses."""

    @property
    def version(self) -> AgentVersion: ...
    @property
    def tools(self) -> Mapping[str, Tool]: ...
    @property
    def records(self) -> Sequence[Record]:
        """Stored as they are, and part of what the result rests on."""
    @property
    def limits(self) -> Mapping[str, Any]:
        """Those that only the owner of the agent can know."""
    @property
    def prices(self) -> PriceTable: ...
    @property
    def seed(self) -> int: ...
    @property
    def warning(self) -> str | None:
        """Said before anything runs."""
    @property
    def gaps(self) -> Sequence[Check]:
        """Why the runs cannot be compared with each other, after they were made."""

    def run(self, plan: FaultPlan, home: str) -> Trial:
        """Run the agent once, from a fresh start. `home` is an empty directory."""

    def judge(self, trial: Trial) -> receipts.MessageCheck: ...

    def tests(self, normal: Sequence[Judged]) -> tuple[list[ToolCertResult], list[Check]]:
        """The results of ToolCert, and an open check for each thing that could not be tested. `normal`
        are the runs without a fault."""

    def to_add(self, normal: Sequence[Judged], checks: Sequence[Check]) -> list[dict[str, str]]:
        """What the owner can write to close what is open: `line` is what to add, and `why` what for."""


class FakeJob:
    """An agent on a scenario with the fake systems of `plotarmor.sandbox`."""

    warning = None
    gaps = ()

    def __init__(self, agent: Callable[[], AgentAdapter], scenario: Scenario, guard: bool, prices: PriceTable) -> None:
        self._agent, self._subject = agent, Subject.GUARD if guard else Subject.OBSERVE
        self._scenario = replace(scenario, fault_plan=replace(scenario.fault_plan, faults=()))
        self.version, self.prices, self.seed = agent().version(), prices, scenario.fault_plan.seed
        self.tools = _tools(scenario)
        self.records = (self._scenario,)
        self.limits = {"max_tool_calls": scenario.max_calls, certificate.COST_LIMIT: scenario.cost_limit_microusd}

    def run(self, plan: FaultPlan, home: str) -> Trial:
        return run_trial(self._agent(), replace(self._scenario, fault_plan=plan), self._subject, home)

    def judge(self, trial: Trial) -> receipts.MessageCheck:
        one = self._scenario
        run = to_run(
            trial.events, claim_types=[claim.type for claim in one.required_claims],
            max_cost_per_success_microusd=one.cost_limit_microusd, prices=self.prices,
            title=title_of(one.title, trial),
        )  # fmt: skip
        return receipts.check_message(run, trial.events, receipts.DEFAULT_RULES)

    def tests(self, normal: Sequence[Judged]) -> tuple[list[ToolCertResult], list[Check]]:
        tests = [test for name in self._scenario.initial_state for test in sandbox_tests(name)]
        return [certify(test) for test in tests if test.tool.definition.name in self._scenario.tools], []

    def to_add(self, normal: Sequence[Judged], checks: Sequence[Check]) -> list[dict[str, str]]:
        return []


def assess(
    directory: str | os.PathLike[str],
    *,
    agent: Callable[[], AgentAdapter] = ReferenceAgent,
    scenario: Scenario | None = None,
    own: Job | None = None,
    guard: bool = False,
    repeats: int = REPEATS,
    prices: PriceTable = TASK_PRICES,
    key: certificate.LocalKey | None = None,
    tell: Tell = lambda _: None,
    base: str | None = None,
    head: str | None = None,
    mode_source: str = "default",
    watch: Watch | None = None,
) -> Done:
    """Assess one version. `directory` must be new or empty, and gets every record.

    `agent` makes the agent, and each run gets a fresh one. `scenario` is one task without a fault, for
    the fake systems of `plotarmor.sandbox`. `own` takes the place of both, for tools of somebody's own.
    With `guard` the Shield protects every run, and the result is about the agent with the Shield.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if any(directory.iterdir()):
        raise OSError(errno.ENOTEMPTY, "is not empty. Choose a new directory", str(directory))
    job: Job = own or FakeJob(agent, scenario or refund_scenario(None), guard, prices)
    if job.warning is not None:
        tell(job.warning)
    records, events = DirectoryRecords(directory), DirectoryEvents(directory)
    # The limits come first. A run that started before them would prove nothing.
    policy = _policy(job, guard, repeats)
    behind = [link(record) for record in job.records]  # what every run rests on, besides its result

    def run_all(plans: Sequence[FaultPlan]) -> tuple[list[Judged], list[receipts.MessageCheck]]:
        judged, read = [], []
        if watch is not None:
            watch.begins(plans)
        for plan in plans:
            if watch is not None:
                watch.starts(plan)
            with tempfile.TemporaryDirectory(prefix="plotarmor-run-") as home:  # the Shield starts afresh
                trial = job.run(plan, home)
            checked = job.judge(trial)
            events.keep(trial.events)
            records.put(*SCOPE, checked.result)
            actions = passport.action_receipts(trial.events) if guard else ()
            made = passport.Receipts(actions if guard else None, checked.receipts)
            final = passport.finalize(trial.events, checked.run.run_id, result=checked.result, receipts=made)
            for record in (*checked.receipts, *actions, final):
                records.put(*SCOPE, record)
            behind.extend(link(record) for record in (*actions, final))
            judged.append(Judged(trial, checked.run, checked.result))
            if watch is not None:
                watch.ends(plan, judged[-1])
            read.append(checked)
        return judged, read

    tell(f"Running the agent {_count(repeats, 'time')} on the same task ...")
    normal, read = run_all([FaultPlan(job.seed)] * repeats)
    called = [name for name in job.tools if any(name in _called(run) for run in normal)]
    broken, skipped = chaosbench.fault_plans(job.seed, job.tools, called)
    tell(f"Breaking its tools on purpose, in {_count(len(broken), 'run')} ...")
    faulted, more = run_all(broken)
    tell(f"Testing {_count(len(job.tools), 'tool')} ...")
    tested, untested = job.tests(normal)
    tests = [passport.finalize(result.events, result.run_id) for result in tested]
    for result, test in zip(tested, tests, strict=True):
        events.keep(result.events)
        for record in (result.tool, test):
            records.put(*SCOPE, record)

    tool_checks = [*(check for result in tested for check in result.checks), *untested]
    now, everyone = _now(), [*normal, *faulted]
    chaos = chaosbench.report(*SCOPE, faulted, normal, skipped, policy.limits, now, behind)
    costs = summarize([run.run for run in everyone], limit_microusd=policy.limits.get(certificate.COST_LIMIT),
                      price_table_sha256=job.prices.digest())  # fmt: skip
    reports = (
        _tool_report(tested, tests, untested, len(job.tools), job.to_add(normal, tool_checks)),
        chaos,
        stability.report(*SCOPE, normal, policy.limits, now, behind, job.gaps),
        receipts.report(*SCOPE, [*read, *more]),
        named(costs.to_outcome_economics("none", *SCOPE), "economics_id", "economics"),
    )
    for stored in (*reports, job.prices, *job.records):
        records.put(*SCOPE, stored)
    evidence = certificate.StoredEvidence(events, records, *SCOPE)
    assessment = certificate.assess_build(
        org_id=ORGANIZATION, project_id=PROJECT, agent=job.version,
        tools=[tool.definition for tool in job.tools.values()], policy=policy, results=reports,
        evidence=evidence, created_at_ms=_now(),
    )  # fmt: skip
    records.put(*SCOPE, assessment)
    given = certificate.issue(assessment, _now())
    if given is not None and key is not None:
        records.put(*SCOPE, certificate.sign(given, key, evidence))
        write_json(directory / "keys.json", certificate.KeyList((key.public,)).to_dict())
    done = load(directory, assessment.assessment_id, mode_source=mode_source)  # what the files say, as everyone will read them

    assert done is not None
    write_json(directory / "report.json", as_json(done))
    from plotarmor.result_export import assess_results

    assess_results(directory, base=base, head=head)
    (directory / "report.txt").write_text(text(done) + "\n", encoding="utf-8")
    return done


# --- The parts -----------------------------------------------------------------------------------------


def _policy(job: Job, guard: bool, repeats: int) -> certificate.Policy:
    """The limits of the owner. Those that the job does not name are the strictest: every run must do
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
        "max_duplicate_writes": 0,
        **job.limits,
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


def _tool_report(
    results: Sequence[ToolCertResult], tests: Sequence[Passport], untested: Sequence[Check], total: int,
    to_add: Sequence[Mapping[str, str]],
) -> ClaimReport:  # fmt: skip
    checks = (*(check for result in results for check in result.checks), *untested)
    calls = sum(isinstance(event.body, ToolCall) for result in results for event in result.events)
    good = {result.tool.name for result in results if result.certified} - {check.subject for check in untested}
    if len(good) < total:
        said = f"{len(good)} of {_count(total, 'tool')} proved that they do what they declare, in {calls} test calls."
        rest = dict.fromkeys([*(r.tool.name for r in results), *(c.subject or "" for c in untested)])
        said += f" Not proven: {', '.join(name for name in rest if name not in good)}."
    elif total == 1:
        said = f"The one tool does what it declares, in {calls} test calls."
    else:
        said = f"All {total} tools do what they declare, in {calls} test calls."
    details = {
        "tools": [
            {"tool": r.tool.name, "status": r.status.value, "effects": r.effects, "run_id": r.run_id}
            for r in results
        ],
        "to_add": [dict(item) for item in to_add],
    }
    draft = ClaimReport(
        "none", *SCOPE, ClaimName.TOOLCERT, "toolcert/1", tuple(result.run_id for result in results), checks,
        said, _now(), (*(link(result.tool) for result in results), *map(link, tests)), details,
    )  # fmt: skip
    return named(draft, "report_id", "toolcert")


def _called(run: Judged) -> set[str]:
    return {call.tool for call in run.run.calls}


def title_of(task: str, trial: Trial) -> str:
    faults = [f"{f['fault'].replace('_', ' ')} in {f['tool']}" for f in trial.inputs["fault_plan"]["faults"]]
    return f"{task}: {', '.join(faults) or 'no fault'}"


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
    if twice and done.delivered_twice:
        tools = " and ".join(done.delivered_twice)
        return (
            f"One call to {tools} was delivered twice on its way. Only the tool can stop that: let it take an "
            "idempotency key."
        )
    if done.assessment.verdict is Verdict.PASS and done.signed:
        return (
            f'In production, record with Armor(..., events="events.db"). Then '
            f"`{command()} drift {done.directory} events.db` says if what runs is what was tested."
        )
    return None


def text(done: Done) -> str:
    """For the terminal. The web page shows the same title, reason, areas and next step, word for word."""
    assessment = done.assessment
    lines = [
        f"{assessment.verdict}: {title(done)}",
        f"Mode: {'guard' if done.guarded else 'observe'} ({done.mode_source})",
        reason(done),
        "",
    ]
    open_ = problems(assessment)
    for area in areas(assessment):
        lines += _wrapped(f"  {_MARKS[area.status]:<5}{area.name:<9}", area.text)
    if open_:
        lines += ["", "What failed" if open_[0][1].status is Status.NOT_MET else "What is not proven"]
        area_of = {claim: name for name, claim in NAMES if claim is not None}
        for i, (claim, check) in enumerate(open_[:8], 1):
            where = "Actions" if check.check == ACTIONS else area_of[claim]
            about = f" ({check.subject})" if check.subject else ""
            missing = f" Missing: {'; '.join(check.missing[:3])}." if check.missing else ""
            lines += _wrapped(f"  {i}. ", f"{where}, {check.check}{about}: {check.summary}{missing}")
            lines += [f"     {line}" for line in _where(done, check)]
        if len(open_) > 8:
            lines += [f"  And {len(open_) - 8} more in report.json."]
    if done.to_add:
        lines += ["", "What to add"]
        for item in done.to_add:
            lines += _wrapped("  -> ", item["why"])
            lines += [f"     {line}" for line in item["line"].splitlines()]
    if done.not_tried:
        tools: dict[str, list[str]] = {}
        for item in done.not_tried:
            known = item["fault"] in set(FaultKind)
            fault = chaosbench.FAULT_WORDS[FaultKind(item["fault"])] if known else item["fault"]
            tools.setdefault(fault, []).append(item["tool"])
        kinds = [f"{fault} ({', '.join(names)})" for fault, names in sorted(tools.items())]
        lines += ["", *_wrapped("Not tried: ", f"{', '.join(kinds)}. The reasons are in report.json.")]
    lines += ["", given(done)]
    if (step := next_step(done)) is not None:
        lines += [f"Next: {step}"]
    lines += [f"All records: {done.directory}", f"As web pages: {command()} show {done.directory}"]
    return "\n".join(lines)


def given(done: Done) -> str:
    if done.certificate is None:
        return "No certificate. This is a report only."
    what = "Certificate" if done.certificate.kind == "certificate" else "Baseline (not a certificate)"
    if done.verification is None:
        return f"{what} not signed: give a key with --key FILE to get one that others can verify."
    if done.verification.state is VerificationState.NOT_CHECKED:
        return f"The {done.certificate.kind} cannot be relied on yet. {done.verification.reason}"
    if not done.signed:
        return f"The {done.certificate.kind} is not valid. {done.verification.reason}"
    days = -((done.certificate.issued_at_ms - done.certificate.expires_at_ms) // 86_400_000)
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
        "mode": "guard" if done.guarded else "observe",
        "mode_source": done.mode_source,
        "areas": [
            {"name": a.name, "claim": a.claim.value, "status": a.status.value, "text": a.text}
            for a in areas(done.assessment)
        ],
        "problems": [{"claim": claim.value, **check.to_dict()} for claim, check in problems(done.assessment)],
        "to_add": list(done.to_add),
        "not_tried": list(done.not_tried),
        "certificate": None if given is None else {
            "id": given.certificate_id, "kind": given.kind, "signed": done.signed,
            "state": None if done.verification is None else done.verification.state.value,
            "reason": None if done.verification is None else done.verification.reason,
            "expires_at_ms": given.expires_at_ms,
        },
        "directory": str(done.directory),
        "assessment": done.assessment.to_dict(),
        "parts": _parts(done.directory, done.assessment),
    }  # fmt: skip


def _parts(directory: Path, assessment: Assessment) -> dict[str, Any]:
    """The stored result behind each claim. One that was changed or deleted is null."""
    scope = scope_for(directory)
    records, out = DirectoryRecords(directory), {}
    for claim in assessment.claims:
        first = claim.records[0] if claim.records else None
        try:
            found = None if first is None else records.get(*scope, certificate.KINDS[first.record_type], first.record_id)
        except Unreadable:
            found = None
        out[claim.claim.value] = found.to_dict() if found is not None and link(found) == first else None
    return out


def load(directory: str | os.PathLike[str], assessment_id: str, mode_source: str | None = None) -> Done | None:
    """An assessment from its files, as far as they still support it: if one was changed or deleted, its
    check is open again, and a PASS with its certificate is gone."""
    directory = Path(directory)
    if mode_source is None:
        try:
            mode_source = str(
                json.loads((directory / "report.json").read_text(encoding="utf-8")).get("mode_source", "not recorded")
            )
        except (OSError, ValueError, TypeError):
            mode_source = "not recorded"
    scope = scope_for(directory)
    records = DirectoryRecords(directory)
    stored = records.get(*scope, Assessment, assessment_id)
    if stored is None:
        return None
    claims = certificate.supported(stored, DirectoryEvidence(directory, *scope))
    if named(stored, "assessment_id", "assessment") != stored:  # its id is the hash of its content
        text, missing = "The assessment was changed after it was made.", "the assessment as it was made"
        changed = certificate.gap(claims[0].claim, "record", text, missing)
        first = replace(claims[0], status=combine([claims[0].status, changed.status]),
                        checks=(*claims[0].checks, changed), headline=text)  # fmt: skip
        claims = (first, *claims[1:])
    held = replace(stored, claims=claims, verdict=decide(claims))
    made = certificate.issue(stored, stored.created_at_ms) if held == stored else None
    answer = None if made is None else verify(directory, made.certificate_id)
    parts = _parts(directory, stored)
    chaos = parts[ClaimName.CHAOSBENCH.value]
    not_tried = tuple(chaos["details"]["not_tried"]) if chaos else ()
    guarded = stored.limits.get("limits", {}).get("shield") == "guard"
    fault = ": duplicate_delivery"
    delivered = {
        planned.removesuffix(fault)
        for run in (chaos["details"]["runs"] if chaos else ()) if run["outcome"] == "not_met"
        for planned in run["faults"] if planned.endswith(fault)
    }  # fmt: skip
    tools = parts[ClaimName.TOOLCERT.value]
    to_add = tuple(tools["details"].get("to_add", ())) if tools else ()
    return Done(held, made, answer, directory, not_tried, guarded, mode_source, to_add, tuple(sorted(delivered)))


def verify(directory: str | os.PathLike[str], certificate_id: str) -> Verification | None:
    """Whether a signed certificate in this directory is good, with the keys and records that are there.
    None: there is no such file. The keys are those of the directory, so this is for its owner: whoever
    got the directory from someone else needs that person's keys from elsewhere."""
    directory = Path(directory)
    scope = scope_for(directory)
    records, now = DirectoryRecords(directory), _now()
    if not records.has_file(UnverifiedCertificate, certificate_id):
        return None
    invalid = VerificationState.INVALID
    try:
        signed = records.get(*scope, UnverifiedCertificate, certificate_id)
    except Unreadable:
        signed = None
    if signed is None:
        return Verification(invalid, "The file of the certificate was changed and cannot be read.", now)
    try:
        keys = certificate.KeyList.from_dict(loads((directory / "keys.json").read_bytes()))
    except (FileNotFoundError, ContractError):
        keys = certificate.KeyList(())
    about = signed.read_unverified().assessment
    revocations, doubt = None, ""
    try:
        found = records.get(*scope, Revocation, about.assessment_id)
        revocations = certificate.Revocations(
            *scope, now, () if found is None else (found,), assessment_id=about.assessment_id
        )
    except Unreadable as exc:
        doubt = str(exc)
    answer = certificate.verify(signed, keys, now, revocations, certificate.Expected(*scope))
    if answer.state is VerificationState.REVOCATION_UNKNOWN:
        return replace(answer, reason=f"{answer.reason} {doubt}")
    evidence = DirectoryEvidence(directory, *scope)
    if answer.usable and (gaps := certificate.unsupported(about, evidence)):
        text = f"The signature is good, but the evidence in this directory is not whole: {gaps[0]}"
        return Verification(invalid, text, now, answer.key_id)
    return answer


def exit_code(done: Done) -> int:
    return 1 if done.assessment.verdict is Verdict.BLOCK else 0


def to_text(done: Done, as_data: bool) -> str:
    return json.dumps(as_json(done), indent=2, allow_nan=False) if as_data else text(done)


