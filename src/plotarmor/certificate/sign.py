"""Signing, verification and revocation. docs/certificates.md explains the answers."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from plotarmor.certificate.evidence import unsupported
from plotarmor.certificate.keys import KeyList, Signer, SigningNotInstalled, decode, ed25519
from plotarmor.certificate.policy import DAY_MS
from plotarmor.contract import Verdict, canonical_json, loads
from plotarmor.interfaces import Conflict, RecordStore
from plotarmor.schema import (
    AgentVersion,
    Assessment,
    Certificate,
    ContractError,
    EvidenceSource,
    Plane,
    Revocation,
    ToolPin,
    UnverifiedCertificate,
    Verification,
    VerificationState,
)
from plotarmor.schema.base import Record

State = VerificationState
CLOCK_SKEW_MS = 5 * 60 * 1000  # two honest clocks may differ by this much
REVOCATIONS_LAST_MS = DAY_MS  # an older answer about revocations is no answer


def sign(certificate: Certificate, signer: Signer, evidence: EvidenceSource) -> UnverifiedCertificate:
    """The signature says that the evidence was there. So every reference is resolved first, and a
    certificate that rests on something else is refused."""
    problems = unsupported(certificate.assessment, evidence)
    if problems:
        raise ContractError("certificate", f"its evidence is not there: {'; '.join(problems[:5])}")
    payload = canonical_json(certificate.to_dict())
    signature = base64.b64encode(signer.sign(payload.encode())).decode()
    return UnverifiedCertificate(certificate.certificate_id, payload, signer.key_id, signature)


@dataclass(frozen=True, slots=True)
class Revocations(Record):
    """The answer about one assessment's revocations, as it was at `at_ms`. An empty list says that
    this assessment has none. `project_wide=True` explicitly covers the whole project instead.
    Without either scope, the answer cannot establish that a certificate is valid."""

    org_id: str
    project_id: str
    at_ms: int
    items: tuple[Revocation, ...] = ()
    assessment_id: str | None = None
    project_wide: bool = False

    def validate(self) -> None:
        if self.project_wide and self.assessment_id is not None:
            raise ContractError("assessment_id", "must be absent for a project-wide revocation answer")


@dataclass(frozen=True, slots=True)
class Expected:
    """What the reader is about to trust, such as the agent that will be released. With `tools`, the
    set of tools must be exactly this one."""

    org_id: str
    project_id: str
    agent: AgentVersion | None = None
    tools: Sequence[ToolPin] | None = None

    def mismatch(self, certificate: Certificate) -> str | None:
        found = certificate.assessment
        if (found.org_id, found.project_id) != (self.org_id, self.project_id):
            return "It is not for this project."  # and does not say for which
        if self.agent is not None:
            wanted, tested = self.agent.to_dict(), found.agent.to_dict()
            for name, words in _PARTS.items():
                if wanted[name] != tested[name]:
                    known = None not in (wanted[name], tested[name])
                    how = "is not the one that was tested" if known else "is known on one side only"
                    return f"The {words} of the agent {how}."
        if self.tools is not None and set(self.tools) != set(found.tools):
            changed = sorted({tool.name for tool in set(self.tools) ^ set(found.tools)})
            return f"It was tested with other tools: {', '.join(changed)}."
        return None


_PARTS = {
    "name": "name",
    "version": "version",
    "model": "model",
    "provider": "model provider",
    "prompt_sha256": "prompt",
    "config_sha256": "configuration",
}


def verify(
    signed: UnverifiedCertificate | Mapping[str, Any] | str | bytes,
    keys: KeyList,
    now_ms: int,
    revocations: Revocations | None,
    expected: Expected | None = None,
) -> Verification:
    """Whether the certificate is good at `now_ms`. It never raises for a bad certificate.

    `signed` may be the JSON as it came from a file or the network. The signature is checked before
    anything in the payload is read."""
    return open_certificate(signed, keys, now_ms, revocations, expected)[0]


def open_certificate(
    signed: UnverifiedCertificate | Mapping[str, Any] | str | bytes,
    keys: KeyList,
    now_ms: int,
    revocations: Revocations | None,
    expected: Expected | None = None,
) -> tuple[Verification, Certificate | None]:
    """The same answer, with the certificate if it is usable. This is the only way to one that may be
    relied on."""
    key_id = None
    try:
        envelope = _envelope(signed)
        key_id = envelope["key_id"]
        key = keys.find(key_id)
        if key is None:
            text = "It was signed with a key that is not in your list of keys."
            return Verification(State.UNKNOWN_KEY, text, now_ms, key_id), None
        if not is_signed(envelope["payload"], envelope["signature"], key.raw()):
            text = "It is not what was signed: the content or the signature was changed."
            return Verification(State.INVALID, text, now_ms, key_id), None
        if key.withdrawn_at_ms is not None:
            because = f": {key.withdrawn_because}" if key.withdrawn_because else "."
            text = f"The key that signed it was withdrawn{because}"
            return Verification(State.KEY_WITHDRAWN, text, now_ms, key_id), None
        certificate = UnverifiedCertificate.from_dict(envelope).read_unverified()
    except SigningNotInstalled as exc:
        return _not_checked(envelope, keys, now_ms, revocations, exc), None
    except ContractError as exc:
        text = f"It cannot be read as a certificate: {exc}"
        return Verification(State.INVALID, text, now_ms, key_id), None

    scope = (certificate.assessment.org_id, certificate.assessment.project_id)
    if revocations is not None and (revocations.org_id, revocations.project_id) != scope:
        revocations = None  # an answer about another project says nothing about this one
    if revocations is not None and revocations.assessment_id not in (None, certificate.assessment.assessment_id):
        revocations = None  # an answer about another assessment says nothing about this one
    state, reason, revocation = _judge(certificate, now_ms, revocations, expected)
    answer = Verification(
        state,
        reason,
        now_ms,
        key_id,
        certificate.certificate_id,
        certificate.kind,
        certificate.expires_at_ms,
        None if revocations is None else revocations.at_ms,
        revocation,
    )
    return answer, certificate if answer.usable else None


def _not_checked(
    envelope: dict[str, Any], keys: KeyList, now_ms: int, revocations: Revocations | None, why: SigningNotInstalled
) -> Verification:
    """Without the library there is no answer about the signature. What takes a certificate back for good
    does not depend on it, and is said all the same."""
    key_id = envelope["key_id"]
    key = keys.find(key_id)
    if key is not None and key.withdrawn_at_ms is not None:
        because = f": {key.withdrawn_because}" if key.withdrawn_because else "."
        return Verification(State.KEY_WITHDRAWN, f"The key that signed it was withdrawn{because}", now_ms, key_id)
    try:
        certificate = UnverifiedCertificate.from_dict(envelope).read_unverified()
    except ContractError as exc:
        return Verification(State.INVALID, f"It cannot be read as a certificate: {exc}", now_ms, key_id)
    if revocations is not None and (
        (revocations.org_id, revocations.project_id) != (certificate.assessment.org_id, certificate.assessment.project_id)
        or revocations.assessment_id not in (None, certificate.assessment.assessment_id)
    ):
        revocations = None
    state, reason, revocation = _judge(certificate, now_ms, revocations, None)
    if state is State.REVOKED:
        return Verification(state, reason, now_ms, key_id, revocation=revocation)
    return Verification(State.NOT_CHECKED, f"The signature was not checked. {why}", now_ms, key_id)


def _judge(
    certificate: Certificate, now_ms: int, revocations: Revocations | None, expected: Expected | None
) -> tuple[VerificationState, str, Revocation | None]:
    about = certificate.assessment
    scope = (about.org_id, about.project_id)
    for item in revocations.items if revocations is not None else ():
        # Another tenant cannot take back this certificate by naming it.
        if (item.org_id, item.project_id) == scope and (
            item.assessment_id == about.assessment_id or item.certificate_id == certificate.certificate_id
        ):
            return State.REVOKED, f"It was revoked: {item.reason}", item
    if expected is not None and (why := expected.mismatch(certificate)):
        return State.MISMATCH, why, None
    if now_ms < certificate.issued_at_ms - CLOCK_SKEW_MS:
        return State.NOT_YET_VALID, "It is dated in the future. Check the clock of this machine.", None
    if now_ms >= certificate.expires_at_ms:
        return State.EXPIRED, "It has expired. Assess the version again.", None
    if revocations is None:
        return State.REVOCATION_UNKNOWN, "Nobody could say whether it was revoked.", None
    if revocations.assessment_id is None and not revocations.project_wide:
        return (
            State.REVOCATION_UNKNOWN,
            "The answer about revocations has no scope. Ask again with revocations_of(records, org_id, "
            "project_id, assessment_id, now_ms), or supply an explicit project-wide list.",
            None,
        )
    if not -CLOCK_SKEW_MS <= now_ms - revocations.at_ms <= REVOCATIONS_LAST_MS:
        return State.REVOCATION_UNKNOWN, "The answer about revocations is not from the last day.", None
    if certificate.kind == "baseline":
        return State.NOT_CERTIFIED, "Not certified. It is a baseline from an assessment with WARN.", None
    return State.VALID, "The certificate is valid.", None


def _envelope(signed: UnverifiedCertificate | Mapping[str, Any] | str | bytes) -> dict[str, Any]:
    if isinstance(signed, UnverifiedCertificate):
        return signed.to_dict()
    data = loads(signed) if isinstance(signed, (str, bytes)) else dict(signed)
    if not isinstance(data, dict):
        raise ContractError("certificate", "must be an object")
    for name in ("certificate_id", "payload", "key_id", "signature"):
        if not isinstance(data.get(name), str) or not data[name].strip():
            raise ContractError(name, "must be a non-empty string")
    if data.setdefault("algorithm", "ed25519") != "ed25519":
        raise ContractError("algorithm", "must be ed25519")
    return data


def payload_sha256(signed: UnverifiedCertificate) -> str:
    """The hash of exactly what was signed. It names a certificate for good."""
    return hashlib.sha256(signed.payload.encode()).hexdigest()


def is_signed(payload: str, signature: str, public_key: bytes) -> bool:
    module = ed25519()
    from cryptography.exceptions import InvalidSignature

    try:
        raw = decode(signature, 64)
        module.Ed25519PublicKey.from_public_bytes(public_key).verify(raw, payload.encode())
    except (InvalidSignature, ValueError):  # ValueError: not base64, or text that is not Unicode
        return False
    return True


# --- Revocation ------------------------------------------------------------------------------------


def certificate_id_of(assessment: Assessment) -> str | None:
    """An assessment has one certificate at most, so its id follows from it. None: it has none."""
    if assessment.plane is not Plane.BUILD or assessment.verdict is Verdict.BLOCK:
        return None
    return f"certificate-{assessment.digest()[:32]}"


def revoke(
    records: RecordStore, org_id: str, project_id: str, assessment_id: str, *,
    at_ms: int, actor: str, reason: str,
) -> Revocation:  # fmt: skip
    """Take back an assessment and its certificate for good. The first revocation stands."""
    assessment = records.get(org_id, project_id, Assessment, assessment_id)
    if assessment is None:
        raise ContractError("assessment_id", f"there is no assessment {assessment_id!r}")
    found = records.get(org_id, project_id, Revocation, assessment_id)
    if found is None:
        made = Revocation(
            org_id, project_id, assessment_id, certificate_id_of(assessment), at_ms, actor, reason
        )
        try:
            records.put(org_id, project_id, made)
            return made
        except Conflict:  # someone else was faster
            found = records.get(org_id, project_id, Revocation, assessment_id)
            assert found is not None
    return found


def revocations_of(
    records: RecordStore, org_id: str, project_id: str, assessment_id: str, now_ms: int
) -> Revocations | None:
    """The store's answer about one assessment. None if the store cannot be asked."""
    try:
        found = records.get(org_id, project_id, Revocation, assessment_id)
    except Exception:  # noqa: BLE001 - whatever is wrong with the store, there is no answer
        return None
    return Revocations(org_id, project_id, now_ms, () if found is None else (found,), assessment_id=assessment_id)
