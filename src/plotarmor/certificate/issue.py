"""What an assessment produces: a certificate for PASS, a baseline for WARN, nothing for BLOCK."""

from __future__ import annotations

from plotarmor.certificate.assess import measured
from plotarmor.certificate.policy import DAY_MS, Policy
from plotarmor.contract import Verdict
from plotarmor.schema import (
    Assessment,
    Behavior,
    Certificate,
    ContractError,
    Plane,
    sha256_of,
)


def certificate_id_of(assessment: Assessment) -> str | None:
    """An assessment has one certificate at most, so its id follows from it."""
    if assessment.plane is not Plane.BUILD or assessment.verdict is Verdict.BLOCK:
        return None
    return f"certificate-{sha256_of(assessment.to_dict())[:32]}"


def issue(assessment: Assessment, issued_at_ms: int) -> Certificate | None:
    """None for a BLOCK: then there is only the report.

    The time until it expires counts from the assessment. Signing an old one again, for example after
    a key was withdrawn, does not make it last longer.
    """
    certificate_id = certificate_id_of(assessment)
    if assessment.plane is not Plane.BUILD:
        raise ContractError("assessment.plane", "must be build: a window in production certifies nothing")
    if certificate_id is None:
        return None
    policy = Policy.from_dict(assessment.limits)
    expires_at_ms = assessment.created_at_ms + policy.valid_days * DAY_MS
    if issued_at_ms < assessment.created_at_ms:
        raise ContractError("issued_at_ms", "cannot be before the assessment")
    if issued_at_ms >= expires_at_ms:
        raise ContractError("issued_at_ms", "the assessment is too old. Assess the version again")
    checks = [check for claim in assessment.claims for check in claim.checks]
    behaviors = []
    for item in policy.comparable:
        value = measured(item.measured_by, checks)
        if value is not None:  # without one, the assessment names it as missing
            behaviors.append(Behavior(item.behavior, value, item.lowest, item.highest))
    return Certificate(
        certificate_id,
        "certificate" if assessment.verdict is Verdict.PASS else "baseline",
        assessment,
        tuple(behaviors),
        issued_at_ms,
        expires_at_ms,
    )
