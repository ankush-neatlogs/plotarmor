"""Finds the certificate or baseline that a running agent is measured against."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from plotarmor.certificate.keys import KeyList
from plotarmor.certificate.sign import Expected, Revocations, open_certificate
from plotarmor.schema import (
    AgentVersion,
    Certificate,
    ContractError,
    UnverifiedCertificate,
    Verification,
    VerificationState,
)


@dataclass(frozen=True, slots=True)
class Baseline:
    """`certificate` is None unless the answer is usable, so nobody compares with a bad one. `signed` is
    what `assess_production` verifies again."""

    verification: Verification
    signed: UnverifiedCertificate
    certificate: Certificate | None


def resolve(
    signed: Iterable[UnverifiedCertificate],
    keys: KeyList,
    now_ms: int,
    revocations: Callable[[str], Revocations | None],
    *,
    org_id: str,
    project_id: str,
    agent: AgentVersion,
    certificate_id: str | None = None,
) -> Baseline | None:
    """`signed` holds the certificates of the project, and `revocations` answers for an assessment id.

    A run that names its certificate is measured against that one only. Otherwise the newest usable one
    of the running version counts. If this version has none that is usable, the answer says why. Only
    if it never had one is the newest of another version of the agent taken: the version then differs,
    which is drift. None: this agent was never assessed with PASS or WARN.
    """
    mine: list[tuple[bool, bool, int, Baseline]] = []
    for item in signed:
        try:
            certificate = item.read_unverified()
        except ContractError:
            continue
        about = certificate.assessment
        if (about.org_id, about.project_id) != (org_id, project_id):
            continue
        if certificate_id is not None and certificate.certificate_id != certificate_id:
            continue
        if certificate_id is None and about.agent.name != agent.name:
            continue
        scope = Expected(org_id, project_id)
        found, opened = open_certificate(item, keys, now_ms, revocations(about.assessment_id), scope)
        if certificate_id is None and found.state in (
            VerificationState.INVALID,
            VerificationState.UNKNOWN_KEY,
        ):
            continue  # nobody we know signed this, so it must not stand in the way of a good one
        same_version = about.agent.version == agent.version
        baseline = Baseline(found, item, opened)
        mine.append((same_version, found.usable, about.created_at_ms, baseline))
    if not mine:
        return None
    return max(mine, key=lambda entry: entry[:3])[3]
