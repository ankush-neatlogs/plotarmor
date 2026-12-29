"""An assessment or certificate as Markdown, for people. It shows what the record says and decides
nothing."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from plotarmor.contract import Status, Verdict, canonical_json
from plotarmor.schema import (
    Assessment,
    Certificate,
    Check,
    ClaimName,
    Plane,
    Verification,
    VerificationState,
    sha256_of,
)
from plotarmor.schema.results import NOT_REQUIRED

MAX_CELL = 300
ACTIONS_CHECK = "chaos.duplicate_writes"
_AREA_NAMES = (
    ("Tools", ClaimName.TOOLCERT),
    ("Faults", ClaimName.CHAOSBENCH),
    ("Actions", None),
    ("Claims", ClaimName.RECEIPTS),
    ("Repeats", ClaimName.STABILITY),
    ("Cost", ClaimName.ECONOMICS),
)


def assessment_areas(assessment: Assessment) -> tuple[tuple[str, ClaimName, Status, str], ...]:
    claims = {claim.claim: claim for claim in assessment.claims}
    result = []
    for name, claim_name in _AREA_NAMES:
        if claim_name is None:
            chaos = claims.get(ClaimName.CHAOSBENCH)
            if chaos is None:
                continue
            checks = [check for check in chaos.checks if check.check == ACTIONS_CHECK]
            check = checks[0] if checks else None
            status = check.status if check else Status.NOT_ASSESSED
            text = check.summary if check else "Nobody counted the writes."
            result.append((name, ClaimName.CHAOSBENCH, status, text))
        else:
            claim = claims.get(claim_name)
            if claim is None:
                continue
            result.append((name, claim_name, claim.status, claim.headline or claim.checks[0].summary))
    return tuple(result)


def assessment_problems(assessment: Assessment) -> tuple[tuple[ClaimName, Check], ...]:
    order = (Status.NOT_MET, Status.INCONCLUSIVE, Status.NOT_ASSESSED)
    found = [
        (claim.claim, check)
        for claim in assessment.claims
        for check in claim.checks
        if check.status in order
    ]
    return tuple(sorted(found, key=lambda item: (order.index(item[1].status), item[1].check != ACTIONS_CHECK)))

def verification_reason(answer: Verification, certificate: Certificate | None = None) -> str:
    if answer.state is VerificationState.EXPIRED and certificate is not None:
        return f"The certificate expired at {certificate.expires_at_ms}. {answer.reason}"
    if answer.state is VerificationState.NOT_YET_VALID and certificate is not None:
        return f"The certificate starts at {certificate.issued_at_ms}. {answer.reason}"
    if answer.state is VerificationState.REVOKED and answer.revocation is not None:
        return f"The certificate was withdrawn at {answer.revocation.at_ms}: {answer.revocation.reason}"
    return answer.reason
def component_digests(certificate: Certificate) -> dict[str, str]:
    """A hash for each part, so that two certificates can be compared by part."""
    about = certificate.assessment
    evidence = [ref.to_dict() for claim in about.claims for check in claim.checks for ref in check.evidence]
    return {
        "certificate": certificate.digest(),
        "assessment": about.digest(),
        "agent": about.agent.digest(),
        "tools": sha256_of([tool.to_dict() for tool in about.tools]),
        "limits": sha256_of(about.limits),
        "claims": sha256_of([claim.to_dict() for claim in about.claims]),
        "evidence": sha256_of(evidence),
        "behaviors": sha256_of([item.to_dict() for item in certificate.behaviors]),
    }


    about = certificate.assessment
    evidence = [ref.to_dict() for claim in about.claims for check in claim.checks for ref in check.evidence]
    return {
        "certificate": certificate.digest(),
        "assessment": about.digest(),
        "agent": about.agent.digest(),
        "tools": sha256_of([tool.to_dict() for tool in about.tools]),
        "limits": sha256_of(about.limits),
        "claims": sha256_of([claim.to_dict() for claim in about.claims]),
        "evidence": sha256_of(evidence),
        "behaviors": sha256_of([item.to_dict() for item in certificate.behaviors]),
    }


def report(
    about: Assessment | Certificate,
    verification: Verification | None = None,
    baseline: Certificate | None = None,
) -> str:
    """`verification` is the current answer about a certificate. Without it the report does not call
    anything valid. `baseline` is the build result behind a production assessment."""
    certificate = about if isinstance(about, Certificate) else None
    assessment = certificate.assessment if certificate else about
    assert isinstance(assessment, Assessment)
    agent = assessment.agent
    title = _title(assessment, certificate)
    if certificate is not None and verification is not None and not verification.usable:
        title = f"Not valid ({_status(verification.state)}): {title}"
    lines = [f"# {title}", ""]
    lines += [f"- Agent: {_text(agent.name)}, version {_text(agent.version)}"]
    lines += [f"- Result: **{assessment.verdict}** ({assessment.plane})"]
    lines += [f"- Assessed: {_time(assessment.created_at_ms)} with {_text(assessment.rules_version)}"]
    lines += [f"- Runs: {len(assessment.run_ids)}"]
    if certificate is not None:
        lines += [f"- Expires: {_time(certificate.expires_at_ms)}"]
        said = "not checked in this report" if verification is None else _text(verification.reason)
        lines += [f"- Now: {said}"]
    if assessment.window is not None and assessment.coverage is not None:
        window, coverage = assessment.window, assessment.coverage
        total = "unknown" if coverage.total_runs is None else str(coverage.total_runs)
        lines += [f"- Window: {_time(window.from_ms)} to {_time(window.to_ms)}"]
        sampled = f"{coverage.sampled_runs} sampled ({_text(coverage.sampling_rule)})"
        rest = f"{coverage.covered_runs - coverage.sampled_runs} not sampled"
        lines += [f"- Coverage: {coverage.covered_runs} of {total} runs, {sampled}, {rest}"]
        lines += [f"- Build result: {_build(assessment, baseline)}"]
    lines += ["", "| Claim | Needed for PASS | Status |", "|---|---|---|"]
    for claim in assessment.claims:
        needed = "no" if claim.claim in NOT_REQUIRED else "yes"
        lines += [f"| {claim.claim} | {needed} | {_status(claim.status)} |"]
    for claim in assessment.claims:
        lines += ["", f"## {claim.claim}: {_status(claim.status)}", ""]
        lines += ["| Check | About | Status | Measured | Limit | What was found |", "|---|---|---|---|---|---|"]
        lines += [_row(check) for check in claim.checks]
    if certificate is not None:
        lines += ["", "## Hashes", "", "| Part | SHA-256 |", "|---|---|"]
        lines += [f"| {name} | {digest} |" for name, digest in component_digests(certificate).items()]
    lines += ["", "This is about the recorded runs. It does not promise what the agent does next.", ""]
    return "\n".join(lines)


def _title(assessment: Assessment, certificate: Certificate | None) -> str:
    if assessment.plane is Plane.PRODUCTION:
        return "Production report"
    if certificate is not None and certificate.kind == "certificate":
        return "Reliability certificate"
    # A PASS without its certificate is not signed, so nothing is certified yet.
    return "Not certified" if assessment.verdict is not Verdict.PASS else "Assessment, not signed"


def _build(assessment: Assessment, baseline: Certificate | None) -> str:
    if assessment.baseline_id is None:
        return "none that can be used"
    if baseline is None or baseline.certificate_id != assessment.baseline_id:
        return _text(assessment.baseline_id)
    kind = "certified" if baseline.kind == "certificate" else "not certified"
    version = _text(baseline.assessment.agent.version)
    return f"{baseline.assessment.verdict}, {kind}, for version {version}"


def _row(check: Check) -> str:
    found = check.summary + (f" Missing: {'; '.join(check.missing)}." if check.missing else "")
    cells = [check.check, check.subject or "", _status(check.status), _value(check.measured)]
    return "| " + " | ".join([*map(_text, cells), _text(_value(check.limit)), _text(found)]) + " |"


def _status(status: Status | VerificationState) -> str:
    return status.replace("_", " ")


def _value(value: Any) -> str:
    return "" if value is None else value if isinstance(value, str) else canonical_json(value)


def _time(at_ms: int) -> str:
    try:
        return f"{datetime.fromtimestamp(at_ms / 1000, UTC):%Y-%m-%d %H:%M} UTC"
    except (ValueError, OverflowError, OSError):
        return f"{at_ms} ms"


def _text(text: str) -> str:
    """Text from outside must not become markup, a link or another row."""
    line = " ".join(text.split())
    if len(line) > MAX_CELL:
        line = line[:MAX_CELL] + "..."
    for char in "\\`*_[]<>|#!&":
        line = line.replace(char, f"&#{ord(char)};" if char in "<>&" else f"\\{char}")
    return line
