"""From checks to PASS, WARN or BLOCK.

The other lanes measure. This file never improves what they report: it can only add a gap that they
did not see, and turn a check that its evidence does not support into `not_assessed`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace

from plotarmor import __version__
from plotarmor.certificate.evidence import Assessed, Evidence, Integrity
from plotarmor.certificate.policy import Policy
from plotarmor.contract import TOOL_CHECKS, RunResult, Status
from plotarmor.schema import (
    AgentVersion,
    Assessment,
    Check,
    ClaimName,
    ClaimResult,
    ContractError,
    Coverage,
    DriftReport,
    EvidenceRef,
    Plane,
    RecordType,
    ToolDef,
    ToolPin,
    Verification,
    Window,
    combine,
    decide,
    sha256_of,
)
from plotarmor.schema.results import PLANE_CLAIMS

RULES_VERSION = f"plotarmor/{__version__}"
Checks = Mapping[ClaimName, Sequence[Check]]

# These claims say "within its limit", so without a limit there is nothing to say.
_NEED_A_LIMIT = (ClaimName.CHAOSBENCH, ClaimName.STABILITY, ClaimName.ECONOMICS)

# A production claim without one of these was assessed only in part.
_PARTS = {
    ClaimName.IDEMPOTENCY: ("idempotency.no_duplicate_actions", "idempotency.readback"),
    ClaimName.DRIFT: (
        "drift.version", "drift.model", "drift.prompt", "drift.config", "drift.tools", "drift.behavior",
        "drift.side_effects",
    ),
}  # fmt: skip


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
    run_ids: Sequence[str],
    policy: Policy,
    checks: Checks,
    evidence: Evidence,
    created_at_ms: int,
) -> Assessment:
    """The result for one agent version. `run_ids` are all runs that the checks rest on, also those of
    ToolCert. The runs of sub-agents need not be named."""
    pins = pin(tools)
    about = _about(org_id, project_id, Plane.BUILD, agent, pins, run_ids, policy.set_at_ms, None)
    given = _by_claim(Plane.BUILD, checks)
    given[ClaimName.TOOLCERT] = _toolcert(given[ClaimName.TOOLCERT], tools)
    given[ClaimName.STABILITY] += _repeats(run_ids, policy)
    for name, item in _comparable(policy, given):
        given[name] += (item,)
    claims = _claims(given, Integrity(evidence, about), _nothing(run_ids))
    return _assessment(
        org_id=org_id, project_id=project_id, plane=Plane.BUILD, agent=agent, tools=pins,
        run_ids=tuple(run_ids), limits=policy.to_dict(), claims=claims, created_at_ms=created_at_ms,
    )  # fmt: skip


def assess_production(
    *,
    org_id: str,
    project_id: str,
    agent: AgentVersion,
    tools: Sequence[ToolDef],
    run_ids: Sequence[str],
    policy: Policy,
    checks: Checks,
    window: Window,
    coverage: Coverage,
    drift: DriftReport | None,
    baseline: Verification | None,
    evidence: Evidence,
    created_at_ms: int,
) -> Assessment:
    """The result for one agent version in one window.

    `baseline` is the answer about the certificate that `drift` compares with, from now. Without one
    that is usable the result is BLOCK. `policy` counts only for windows that open after it was set.
    """
    if policy.set_at_ms > window.from_ms:
        raise ContractError("policy.set_at_ms", "limits apply only to windows that open after they were set")
    if created_at_ms < window.to_ms:
        raise ContractError("created_at_ms", "the window is still open")
    if ClaimName.DRIFT in checks:
        raise ContractError("checks", "the drift checks come from the drift report")
    pins = pin(tools)
    about = _about(org_id, project_id, Plane.PRODUCTION, agent, pins, run_ids, policy.set_at_ms, window)
    given = _by_claim(Plane.PRODUCTION, checks)
    why = _no_baseline(drift, baseline, about, created_at_ms)
    if why is None and drift is not None:
        given[ClaimName.DRIFT] = drift.checks + _absent(ClaimName.DRIFT, drift.checks)
    else:
        given[ClaimName.DRIFT] = (gap("drift.baseline", "There is no baseline to compare with.", why or ""),)
    given[ClaimName.IDEMPOTENCY] += _absent(ClaimName.IDEMPOTENCY, given[ClaimName.IDEMPOTENCY])
    given[ClaimName.RECEIPTS] += _sample(coverage)
    given[ClaimName.PASSPORT] += _counted(coverage, run_ids)
    claims = _claims(given, Integrity(evidence, about), _nothing(run_ids))
    return _assessment(
        org_id=org_id, project_id=project_id, plane=Plane.PRODUCTION, agent=agent, tools=pins,
        run_ids=tuple(run_ids), limits=policy.to_dict(), claims=claims, created_at_ms=created_at_ms,
        window=window, coverage=coverage,
        baseline_id=drift.certificate_id if why is None and drift is not None else None,
    )  # fmt: skip


def from_results(name: str, results: Sequence[RunResult]) -> Check:
    """One check of the referee over many runs, such as `idempotency.no_duplicate_actions`. It takes
    the status of the worst run, and counts the runs behind each status."""
    found = [(result, i, f) for result in results for i, f in enumerate(result.findings) if f.check == name]
    status = combine(finding.status for _, _, finding in found)
    counts: dict[str, int] = {}
    for _, _, finding in found:
        counts[finding.status.value] = counts.get(finding.status.value, 0) + 1
    if not found:
        return gap(name, "No run was checked.", "a run with this check")
    # All runs that decide the status, but for a pass every one.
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


def gap(name: str, summary: str, missing: str, subject: str | None = None) -> Check:
    return Check(name, subject, Status.NOT_ASSESSED, summary, (), (missing,))


# --- What the lanes may have left out --------------------------------------------------------------


def _by_claim(plane: Plane, checks: Checks) -> dict[ClaimName, tuple[Check, ...]]:
    unknown = set(checks) - set(PLANE_CLAIMS[plane])
    if unknown:
        raise ContractError("checks", f"{', '.join(sorted(unknown))} is no claim of the {plane} plane")
    for name, items in checks.items():
        # Economics can give no worse than WARN, so a failed check must not hide there.
        for check in items:
            if check.check.startswith("economics.") != (name is ClaimName.ECONOMICS):
                raise ContractError(f"checks.{name}", f"{check.check} belongs to another claim")
    return {name: tuple(checks.get(name, ())) for name in PLANE_CLAIMS[plane]}


def _claims(
    given: dict[ClaimName, tuple[Check, ...]], integrity: Integrity, more: tuple[Check, ...]
) -> tuple[ClaimResult, ...]:
    out = []
    for name, checks in given.items():
        checks += tuple(replace(check, check=f"{name}.{check.check}") for check in more)
        if not checks:
            text = f"No result for {name} was given."
            checks = (gap(f"{name}.result", text, f"the checks of {name}"),)
        claim = integrity.claim(name, checks)
        unlimited = name in _NEED_A_LIMIT and all(check.limit is None for check in claim.checks)
        if claim.status is Status.MET and unlimited:
            text = "The owner set no limit, so nobody can say that it was kept."
            claim = integrity.claim(name, (*claim.checks, gap(f"{name}.limit", text, "a limit")))
        out.append(claim)
    return tuple(out)


def _nothing(run_ids: Sequence[str]) -> tuple[Check, ...]:
    if len(set(run_ids)) != len(run_ids):
        raise ContractError("run_ids", "name a run twice")
    return () if run_ids else (gap("runs", "There was no run to check.", "a run"),)


def _toolcert(checks: tuple[Check, ...], tools: Sequence[ToolDef]) -> tuple[Check, ...]:
    """Every tool needs every check of the promise. Only its owner can say, in its definition, that one
    does not apply."""
    out = []
    defined = {tool.name: tool for tool in tools}
    for check in checks:
        tool = defined.get(check.subject or "")
        if tool is None:
            text = f"This is about {check.subject or 'no tool'}, which is not a tool of this version."
            check = _replaced(check, text, "a check of a tool of this version")
        elif check.status is Status.NOT_APPLICABLE:
            reason = tool.not_applicable.get(check.check.removeprefix("toolcert."))
            if reason is None:
                text = "The definition of the tool does not say that this check cannot apply."
                check = _replaced(check, text, "the check, or the owner's reason in the tool definition")
        out.append(check)
    for tool in sorted(tools, key=_name):
        mine = {check.check: check.status for check in out if check.subject == tool.name}
        for name in TOOL_CHECKS:
            if f"toolcert.{name}" not in mine:
                text = f"{tool.name} was not tested for {name}."
                out.append(gap(f"toolcert.{name}", text, f"the {name} check of {tool.name}", tool.name))
        if set(mine.values()) == {Status.NOT_APPLICABLE}:
            text = f"No check applies to {tool.name}, so it was not tested at all."
            out.append(gap("toolcert.any", text, f"a check that applies to {tool.name}", tool.name))
    if not tools:
        out.append(gap("toolcert.any", "The version has no tools to test.", "a tool"))
    return tuple(out)


def _repeats(run_ids: Sequence[str], policy: Policy) -> tuple[Check, ...]:
    if len(run_ids) >= policy.repeats:
        return ()
    text = f"The owner asked for {policy.repeats} repeats, and there are {len(run_ids)} runs."
    return (gap("stability.repeats", text, "the other repeats"),)


def _comparable(
    policy: Policy, given: Mapping[ClaimName, tuple[Check, ...]]
) -> list[tuple[ClaimName, Check]]:
    out = []
    for item in policy.comparable:
        if measured(item.measured_by, (check for checks in given.values() for check in checks)) is None:
            text = f"Production will be compared on {item.behavior}, but nothing measured it."
            missing = f"one measured value of {item.measured_by}"
            # An unknown cost gives WARN and not BLOCK, also when production is compared on it.
            cost = item.measured_by.startswith("economics.")
            claim = ClaimName.ECONOMICS if cost else ClaimName.STABILITY
            out.append((claim, gap(f"{claim}.comparable", text, missing, item.behavior)))
    return out


def measured(name: str, checks: Iterable[Check]) -> float | None:
    """The one number that a check of this name measured. None if there is none, or several."""
    found = [check for check in checks if check.check == name]
    if len(found) != 1 or found[0].status not in (Status.MET, Status.NOT_MET):
        return None
    value = found[0].measured
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _sample(coverage: Coverage) -> tuple[Check, ...]:
    if coverage.sampled_runs >= min(coverage.minimum_sample, coverage.covered_runs):
        return ()
    text = f"{coverage.sampled_runs} of {coverage.covered_runs} runs were sampled."
    return (gap("receipts.sample", text, f"a sample of at least {coverage.minimum_sample} runs"),)


def _absent(name: ClaimName, checks: Sequence[Check]) -> tuple[Check, ...]:
    there = {check.check for check in checks}
    return tuple(
        gap(part, "Nobody checked this.", f"the check {part}") for part in _PARTS[name] if part not in there
    )


def _counted(coverage: Coverage, run_ids: Sequence[str]) -> tuple[Check, ...]:
    """A run that PlotArmor never saw cannot be noticed from PlotArmor's own records."""
    if coverage.total_runs is None:
        text = "Only PlotArmor counted the runs, so a run that it missed would not be noticed."
        return (gap("passport.count", text, "a run count from another source"),)
    if len(run_ids) < coverage.covered_runs:
        text = f"{coverage.covered_runs} runs were covered, and {len(run_ids)} are on record."
        return (gap("passport.count", text, "the record of every covered run"),)
    return ()


def _no_baseline(
    drift: DriftReport | None, baseline: Verification | None, about: Assessed, now_ms: int
) -> str | None:
    """Why there is nothing to measure against, or None."""
    if baseline is None:
        return "a certificate or baseline of this agent"
    if not baseline.usable:
        return f"a usable certificate or baseline. {baseline.reason}"
    # An answer from the start of the window says nothing about now.
    if not baseline.checked_at_ms <= now_ms < (baseline.expires_at_ms or 0):
        return "a certificate or baseline that is valid now"
    if about.window is not None and baseline.checked_at_ms < about.window.to_ms:
        return "an answer about the certificate from after the window"
    if drift is None:
        return "the comparison with the certificate"
    if (drift.org_id, drift.project_id) != (about.org_id, about.project_id):
        raise ContractError("drift", "is from another project")
    if (drift.certificate_id, drift.running, drift.window) != (
        baseline.certificate_id,
        about.agent,
        about.window,
    ):
        raise ContractError("drift", "is about another certificate, version or window")
    return None


# --- Building the record ---------------------------------------------------------------------------


def _replaced(check: Check, summary: str, missing: str) -> Check:
    return replace(check, status=Status.NOT_ASSESSED, summary=summary, missing=(missing,))


def _name(tool: ToolDef) -> str:
    return tool.name


def _about(
    org_id: str, project_id: str, plane: Plane, agent: AgentVersion, pins: tuple[ToolPin, ...],
    run_ids: Sequence[str], set_at_ms: int, window: Window | None,
) -> Assessed:  # fmt: skip
    tools = {item.name: item.definition_sha256 for item in pins}
    return Assessed(org_id, project_id, plane, agent, tools, frozenset(run_ids), set_at_ms, window)


def _assessment(*, claims: tuple[ClaimResult, ...], **rest: object) -> Assessment:
    """The id is made from the content, so the same assessment is never stored twice."""
    data = {
        **rest, "assessment_id": "none", "claims": claims, "verdict": decide(claims),
        "rules_version": RULES_VERSION,
    }  # fmt: skip
    draft = Assessment.from_dict(data)
    return replace(draft, assessment_id=f"assessment-{sha256_of(draft.to_dict())[:32]}")
