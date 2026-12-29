"""From results to PASS, WARN or BLOCK.

The other lanes measure and store what they found. This file never improves on that: it can only add a
gap that they did not see, and turn a check that its evidence does not support into `not_assessed`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from plotarmor import __version__
from plotarmor.certificate.cost import COST, cost_checks
from plotarmor.certificate.evidence import Assessed, Integrity, gap
from plotarmor.certificate.keys import KeyList
from plotarmor.certificate.policy import Policy
from plotarmor.certificate.sign import Expected, Revocations, open_certificate, payload_sha256
from plotarmor.contract import RunResult, Status
from plotarmor.schema import (
    AgentVersion,
    Assessment,
    Certificate,
    Check,
    ClaimName,
    ClaimReport,
    ClaimResult,
    ContractError,
    Coverage,
    DriftReport,
    EvidenceRef,
    EvidenceSource,
    OutcomeEconomics,
    Plane,
    ReceiptReport,
    RecordRef,
    RecordType,
    ToolDef,
    ToolPin,
    UnverifiedCertificate,
    Window,
    combine,
    decide,
    sha256_of,
)
from plotarmor.schema.results import NEEDED_CHECKS, PLANE_CLAIMS, check_name, link, named

RULES_VERSION = f"plotarmor/{__version__}"

Result = ClaimReport | ReceiptReport | OutcomeEconomics

# These claims say "within its limit", so without a limit there is nothing to say.
_NEED_A_LIMIT = (ClaimName.CHAOSBENCH, ClaimName.STABILITY, ClaimName.ECONOMICS)


def pin(tools: Sequence[ToolDef]) -> tuple[ToolPin, ...]:
    """The exact tool definitions, in name order. A second definition of a tool is refused."""
    pins = tuple(ToolPin(tool.name, tool.version, tool.digest()) for tool in sorted(tools, key=_name))
    if len({item.name for item in pins}) != len(pins):
        raise ContractError("tools", "have two definitions with one name")
    return pins


def assess_build(
    *,
    org_id: str,
    project_id: str,
    agent: AgentVersion,
    tools: Sequence[ToolDef],
    policy: Policy,
    results: Sequence[Result],
    evidence: EvidenceSource,
    created_at_ms: int,
) -> Assessment:
    """The result for one agent version.

    `tools` are those of the agent and its sub-agents. `results` are the stored reports of the lanes,
    one for each claim. A claim without one, or with one that is not stored, is `not_assessed`.
    """
    found = _by_claim(Plane.BUILD, results, policy, None, (org_id, project_id))
    tested = found[ClaimName.TOOLCERT]
    tested.checks = _toolcert(tested.checks, tools)
    stable = found[ClaimName.STABILITY]
    if stable.record is not None and len(stable.run_ids) < policy.repeats:
        text = f"The owner asked for {policy.repeats} repeats, and there are {len(stable.run_ids)}."
        stable.add("runs", text, "the other repeats")
    _need_comparable(policy, found)
    return _assessment(
        found, evidence, policy, _runs(found.values()),
        org_id=org_id, project_id=project_id, plane=Plane.BUILD, agent=agent, tools=pin(tools),
        created_at_ms=created_at_ms,
    )  # fmt: skip


def assess_production(
    *,
    org_id: str,
    project_id: str,
    agent: AgentVersion,
    tools: Sequence[ToolDef],
    policy: Policy,
    results: Sequence[Result],
    window: Window,
    coverage: Coverage,
    drift: DriftReport | None,
    baseline: UnverifiedCertificate | None,
    keys: KeyList,
    revocations: Revocations | None,
    evidence: EvidenceSource,
    created_at_ms: int,
) -> Assessment:
    """The result for one agent version in one window.

    `baseline` is the certificate that `drift` compares with. It is verified here, at the time of the
    assessment. Without one that is usable and for this agent, the result is BLOCK. `policy` counts
    only for windows that open after it was set.
    """
    if policy.set_at_ms > window.from_ms:
        raise ContractError("policy.set_at_ms", "limits apply only to windows that open after they were set")
    if created_at_ms < window.to_ms:
        raise ContractError("created_at_ms", "the window is still open")
    scope = (org_id, project_id)
    certificate, why = _open_baseline(baseline, keys, revocations, scope, agent, created_at_ms)
    found = _by_claim(Plane.PRODUCTION, results, policy, certificate, scope)
    if certificate is None:
        found[ClaimName.DRIFT].add("baseline", "There is no baseline to compare with.", why)
    elif drift is not None:
        about = (drift.org_id, drift.project_id, drift.certificate_id, drift.running, drift.window)
        if about != (*scope, certificate.certificate_id, agent, window):
            raise ContractError("drift", "is about another project, certificate, version or window")
        found[ClaimName.DRIFT] = _Found(
            ClaimName.DRIFT, drift.checks, RULES_VERSION, drift.run_ids, (link(drift),), drift
        )
    runs = _covered(found, coverage)
    return _assessment(
        found, evidence, policy, runs,
        org_id=org_id, project_id=project_id, plane=Plane.PRODUCTION, agent=agent, tools=pin(tools),
        created_at_ms=created_at_ms, window=window, coverage=coverage,
        baseline_id=certificate.certificate_id if certificate else None,
        baseline_sha256=payload_sha256(baseline) if certificate and baseline else None,
    )  # fmt: skip


def report_from_results(
    claim: ClaimName, org_id: str, project_id: str, results: Sequence[RunResult], created_at_ms: int
) -> ClaimReport:
    """The report of a claim that the referee already checks in each run, such as `idempotency`."""
    if any((r.scope.org_id, r.scope.project_id) != (org_id, project_id) for r in results):
        raise ContractError("results", "are from another project")
    checks = tuple(from_results(check_name(claim, name), results) for name in NEEDED_CHECKS[claim])
    records = tuple(RecordRef(RecordType.RUN_RESULT, r.run_id, sha256_of(r.to_dict())) for r in results)
    versions = ", ".join(sorted({result.engine_version for result in results})) or __version__
    draft = ClaimReport(
        "none", org_id, project_id, claim, f"referee/{versions}", tuple(r.run_id for r in results),
        checks, " ".join(check.summary for check in checks), created_at_ms, records,
    )  # fmt: skip
    return named(draft, "report_id", f"report-{claim}")


def from_results(name: str, results: Sequence[RunResult]) -> Check:
    """One check of the referee over many runs. It takes the status of the worst run, and counts the
    runs behind each status."""
    found = [(result, i, f) for result in results for i, f in enumerate(result.findings) if f.check == name]
    if not found:
        return Check(name, None, Status.NOT_ASSESSED, "No run was checked.", (), ("a run with this check",))
    status = combine(finding.status for _, _, finding in found)
    counts: dict[str, int] = {}
    for _, _, finding in found:
        counts[finding.status.value] = counts.get(finding.status.value, 0) + 1
    deciding = [item for item in found if item[2].status is status] or found
    refs = tuple(
        EvidenceRef.to(
            result.run_id, RecordType.RUN_RESULT, result.run_id, result.to_dict(), f"findings.{i}.status"
        )
        for result, i, _ in deciding
    )
    first = deciding[0]
    summary = f"{first[2].summary} ({first[0].run_id})" if len(found) > 1 else first[2].summary
    missing: tuple[str, ...] = ()
    if status is Status.MET:
        summary = f"Met in {len(refs)} of {len(found)} runs, and does not apply to the others."
        if len(refs) == len(found):
            summary = f"Met in all {len(found)} runs."
    elif status is Status.NOT_ASSESSED:
        missing = tuple(dict.fromkeys(f"{text} ({r.run_id})" for r, _, f in deciding for text in f.missing))
        missing = missing or ("a run to which this check applies",)
    return Check(name, None, status, summary, refs, missing, counts)


# --- What the lanes found ----------------------------------------------------------------------------


@dataclass(slots=True)
class _Found:
    """One claim on its way into the assessment."""

    claim: ClaimName
    checks: tuple[Check, ...] = ()
    rules_version: str | None = None
    run_ids: tuple[str, ...] = ()
    records: tuple[RecordRef, ...] = ()
    record: object = None  # None: no lane reported this claim
    headline: str | None = None

    def add(self, name: str, summary: str, missing: str, subject: str | None = None) -> None:
        self.checks += (gap(self.claim, name, summary, missing, subject),)


def _by_claim(
    plane: Plane, results: Sequence[Result], policy: Policy, baseline: Certificate | None,
    scope: tuple[str, str],
) -> dict[ClaimName, _Found]:  # fmt: skip
    out = {claim: _Found(claim) for claim in PLANE_CLAIMS[plane]}
    for result in results:
        if (result.org_id, result.project_id) != scope:
            raise ContractError("results", "are from another project")
        if isinstance(result, ClaimReport):
            claim, checks, version = result.claim, result.checks, result.rules_version
        elif isinstance(result, ReceiptReport):
            claim, checks, version = ClaimName.RECEIPTS, result.checks, result.rules_version
        else:
            claim, checks, version = ClaimName.ECONOMICS, cost_checks(result, policy, baseline), RULES_VERSION
        typed = claim in (ClaimName.RECEIPTS, ClaimName.ECONOMICS, ClaimName.DRIFT)
        if claim not in out or (typed and isinstance(result, ClaimReport)):
            raise ContractError("results", f"a {type(result).__name__} cannot report {claim} here")
        if out[claim].record is not None:
            raise ContractError("results", f"report {claim} twice")
        if isinstance(result, OutcomeEconomics):
            table = result.price_table_sha256
            behind: tuple[RecordRef, ...] = () if table is None else (RecordRef(RecordType.PRICE_TABLE, table, table),)
        else:
            behind = result.records
        records = (link(result), *behind)
        said = _headline(result, checks)
        out[claim] = _Found(claim, checks, version, result.run_ids, records, result, said)
    return out


def _headline(result: Result, checks: Sequence[Check]) -> str:
    if isinstance(result, ClaimReport):
        return result.headline
    if isinstance(result, OutcomeEconomics):
        return checks[0].summary
    proven, false, open_ = (
        sum(getattr(count, name) for count in result.counts) for name in ("proven", "contradicted", "unproven")
    )
    total = proven + false + open_
    if not total:
        return f"No final claim was made in {len(result.run_ids)} runs, so there was nothing to hold it against."
    if proven == total:
        return (
            f"The agent told no lie: each of its {total} statements names something that really happened. "
            "If it happened too often, that stands under Actions."
        )
    text = f"{proven} of {total} statements in {len(result.run_ids)} final messages are true by the records"
    return f"{text}, {false} are false and {open_} could not be settled."


# --- What they may have left out ---------------------------------------------------------------------


def _toolcert(checks: tuple[Check, ...], tools: Sequence[ToolDef]) -> tuple[Check, ...]:
    """Only the owner of a tool can say, in its definition, that a check does not apply."""
    out = []
    defined = {tool.name: tool for tool in tools}
    for check in checks:
        tool = defined.get(check.subject or "")
        if tool is None:
            text = f"This is about {check.subject or 'no tool'}, which is not a tool of this version."
            check = _replaced(check, text, "a check of a tool of this version")
        elif check.status is Status.NOT_APPLICABLE and not _excused(tool, check):
            text = "The definition of the tool does not say that this check cannot apply."
            check = _replaced(check, text, "the check, or the owner's reason in the tool definition")
        out.append(check)
    return tuple(out)


def _excused(tool: ToolDef, check: Check) -> bool:
    name = check.check.removeprefix("toolcert.")
    # A tool that is declared as a read has nothing to repeat and nothing to read back.
    return name in tool.not_applicable or (not tool.writes and name in ("idempotency", "read_back"))


def _need_comparable(policy: Policy, found: dict[ClaimName, _Found]) -> None:
    checks = [check for item in found.values() for check in item.checks]
    for item in policy.comparable:
        if measured(item.measured_by, checks) is None:
            # An unknown cost gives WARN and not BLOCK, also when production is compared on it.
            claim = ClaimName.ECONOMICS if item.behavior == COST else ClaimName.STABILITY
            text = f"Production will be compared on {item.behavior}, but nothing measured it."
            found[claim].add("comparable", text, f"one measured value of {item.measured_by}", item.behavior)


def measured(name: str, checks: Iterable[Check]) -> float | None:
    """The one number that a check of this name measured. None if there is none, or several."""
    found = [check for check in checks if check.check == name]
    if len(found) != 1 or found[0].status not in (Status.MET, Status.NOT_MET):
        return None
    value = found[0].measured
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _covered(found: dict[ClaimName, _Found], coverage: Coverage) -> tuple[str, ...]:
    """The runs of the window. Every claim but Receipts must be about all of them."""
    passports, receipts = found[ClaimName.PASSPORT], found[ClaimName.RECEIPTS]
    runs = passports.run_ids or _runs(found.values())
    if coverage.total_runs is None:
        # A run that PlotArmor never saw cannot be noticed from PlotArmor's own records.
        text = "Only PlotArmor counted the runs, so a run that it missed would not be noticed."
        passports.add("runs", text, "a run count from another source")
    for item in found.values():
        if not set(item.run_ids) <= set(runs):
            raise ContractError("results", f"{item.claim} is about a run that is not in the window")
        if item.record is not None and item is not receipts and len(item.run_ids) < coverage.covered_runs:
            text = f"{coverage.covered_runs} runs were covered, and this is about {len(item.run_ids)}."
            item.add("runs", text, "the other covered runs")
    sample = receipts.record.sample if isinstance(receipts.record, ReceiptReport) else None
    if sample is not None and (sample.covered_runs, len(sample.run_ids)) != (
        coverage.covered_runs,
        coverage.sampled_runs,
    ):
        raise ContractError("coverage", "is not that of the sample in the receipt report")
    checked = min(coverage.sampled_runs, len(receipts.run_ids))
    if checked < min(max(coverage.minimum_sample, coverage.sampled_runs), coverage.covered_runs):
        text = f"{checked} of {coverage.covered_runs} runs were sampled and checked."
        receipts.add("sample", text, f"a sample of at least {coverage.minimum_sample} runs")
    return runs


def _open_baseline(
    baseline: UnverifiedCertificate | None, keys: KeyList, revocations: Revocations | None,
    scope: tuple[str, str], agent: AgentVersion, now_ms: int,
) -> tuple[Certificate | None, str]:  # fmt: skip
    """The certificate to measure against, or why there is none."""
    if baseline is None:
        return None, "a certificate or baseline of this agent"
    answer, certificate = open_certificate(baseline, keys, now_ms, revocations, Expected(*scope))
    if certificate is None:
        return None, f"a usable certificate or baseline. {answer.reason}"
    if certificate.assessment.agent.name != agent.name:
        return None, "a certificate or baseline of this agent. The given one is for another agent"
    return certificate, ""


# --- Building the record ---------------------------------------------------------------------------


def _replaced(check: Check, summary: str, missing: str) -> Check:
    return replace(check, status=Status.NOT_ASSESSED, summary=summary, missing=(missing,))


def _name(tool: ToolDef) -> str:
    return tool.name


def _runs(found: Iterable[_Found]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(run_id for item in found for run_id in item.run_ids))


def _assessment(
    found: dict[ClaimName, _Found], evidence: EvidenceSource, policy: Policy, run_ids: tuple[str, ...],
    **rest: Any,
) -> Assessment:  # fmt: skip
    """Complete the claims, hold them against the stored evidence, and apply the result rule."""
    draft = {
        **rest, "assessment_id": "none", "run_ids": run_ids, "limits": policy.to_dict(),
        "rules_version": RULES_VERSION,
    }  # fmt: skip
    about = Assessed(
        rest["org_id"], rest["project_id"], rest["plane"], rest["agent"],
        {item.name: item.definition_sha256 for item in rest["tools"]}, frozenset(run_ids),
        policy, rest.get("window"),
    )  # fmt: skip
    integrity, claims = Integrity(evidence, about), []
    for item in found.values():
        if item.record is None and not item.checks:
            item.add("result", f"No result for {item.claim} was given.", f"the report of {item.claim}")
        elif item.record is not None and not item.run_ids:
            item.add("runs", "There was no run to check.", "a run")
        if item.claim in _NEED_A_LIMIT:
            for check in item.checks:
                if check.status is Status.MET and check.limit is None:
                    text = "The owner set no limit, so nobody can say that it was kept."
                    item.add("limit", text, f"a limit for {check.check}", check.subject)
        status = combine(check.status for check in item.checks)
        claim = ClaimResult(
            item.claim, status, item.checks, item.rules_version, item.run_ids, item.records, item.headline
        )
        claims.append(integrity.claim(claim))
    made = Assessment.from_dict({**draft, "claims": tuple(claims), "verdict": decide(claims)})
    return named(made, "assessment_id", "assessment")
