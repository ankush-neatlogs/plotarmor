"""Stored assessment, certificate and drift operations for the service API."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from plotarmor import certificate, passport
from plotarmor.contract import ContractError, RunResult, Status, Verdict
from plotarmor.drift.behavior import ObservedRun
from plotarmor.drift.compare import compare
from plotarmor.schema import (
    ActionReceipt,
    AgentVersion,
    Assessment,
    Certificate,
    ClaimName,
    ClaimReceipt,
    ClaimReport,
    DriftReport,
    OutcomeEconomics,
    Passport,
    PriceTable,
    ReceiptReport,
    Record,
    RecordRef,
    Revocation,
    Scenario,
    ToolDef,
    UnverifiedCertificate,
    Verification,
    VerificationState,
    Window,
    sha256_of,
)
from plotarmor.storage import Database, PostgresEventStore, PostgresRecordStore, read_keys

SCHEMA = "plotarmor.assess/v1"

_RECORDS: dict[str, type[Any]] = {
    cls.__name__: cls
    for cls in (
        ActionReceipt,
        Assessment,
        ClaimReceipt,
        ClaimReport,
        DriftReport,
        OutcomeEconomics,
        Passport,
        PriceTable,
        ReceiptReport,
        Revocation,
        RunResult,
        Scenario,
        ToolDef,
        UnverifiedCertificate,
        Certificate,
    )
}
_RECORDS_BY_SCHEMA: dict[str, type[Any]] = {}
for _kind in _RECORDS.values():
    _field = getattr(_kind, "__dataclass_fields__", {}).get("schema_version")
    if _field is not None and isinstance(_field.default, str):
        _RECORDS_BY_SCHEMA[_field.default] = _kind


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def parse_record(data: Any) -> Record | RunResult:
    if not isinstance(data, dict):
        raise ContractError("records", "must hold objects")
    if "payload" in data and "signature" in data:
        kind: type[Any] = UnverifiedCertificate
    else:
        version = data.get("schema_version")
        if not isinstance(version, str):
            raise ContractError("schema_version", "is required")
        found_kind = _RECORDS_BY_SCHEMA.get(version)
        if found_kind is None:
            raise ContractError("records", f"has an unknown schema {version!r}")
        kind = found_kind
    return kind.from_dict(data)


def assessment_bundle(
    body: Mapping[str, Any], org_id: str, project_id: str
) -> tuple[Assessment, tuple[Record | RunResult, ...], certificate.KeyList | None]:
    if "assessment" in body:
        assessment_data = body["assessment"]
        raw_records = body.get("records", ())
        raw_keys = body.get("keys")
    else:
        assessment_data = body
        raw_records = ()
        raw_keys = None
    assessment = Assessment.from_dict(assessment_data)
    if (assessment.org_id, assessment.project_id) != (org_id, project_id):
        raise ContractError("assessment", "belongs to another organization or project")
    if isinstance(raw_records, dict):
        raw_records = list(raw_records.values())
    if not isinstance(raw_records, (list, tuple)):
        raise ContractError("records", "must be a list")
    records = [parse_record(item) for item in raw_records]
    if not any(isinstance(item, Assessment) and item.assessment_id == assessment.assessment_id for item in records):
        records.insert(0, assessment)
    for record in records:
        if not isinstance(record, (PriceTable, Scenario, ToolDef)):
            from plotarmor.interfaces import check_scope

            check_scope(org_id, project_id, record)
    keys = None if raw_keys is None else certificate.KeyList.from_dict(raw_keys)
    return assessment, tuple(records), keys


def assessment_part(
    records: PostgresRecordStore, assessment: Assessment, claim_name: str
) -> Record | RunResult | None:
    claim = next((item for item in assessment.claims if item.claim.value == claim_name), None)
    if claim is None or not claim.records:
        return None
    ref = claim.records[0]
    if not isinstance(ref, RecordRef):
        return None
    kind = certificate.KINDS.get(ref.record_type)
    if kind is None:
        return None
    found = records.get(assessment.org_id, assessment.project_id, kind, ref.record_id)
    if found is None or sha256_of(found.to_dict()) != ref.sha256:
        return None
    return found


def parts_of(records: PostgresRecordStore, assessment: Assessment) -> dict[str, dict[str, Any] | None]:
    return {
        claim.value: None
        if (found := assessment_part(records, assessment, claim.value)) is None
        else found.to_dict()
        for claim in (
            ClaimName.TOOLCERT,
            ClaimName.CHAOSBENCH,
            ClaimName.STABILITY,
            ClaimName.RECEIPTS,
            ClaimName.ECONOMICS,
        )
    }


def verify_certificate(
    database: Database,
    events: PostgresEventStore,
    records: PostgresRecordStore,
    signed: UnverifiedCertificate,
    org_id: str,
    project_id: str,
) -> Verification:
    checked = now_ms()
    keys = read_keys(database, org_id, project_id)
    about = signed.read_unverified().assessment
    revocations = certificate.revocations_of(records, org_id, project_id, about.assessment_id, checked)
    answer = certificate.verify(signed, keys, checked, revocations, certificate.Expected(org_id, project_id))
    if answer.usable:
        evidence = certificate.StoredEvidence(events, records, org_id, project_id)
        if gaps := certificate.unsupported(about, evidence):
            answer = replace(
                answer,
                state=VerificationState.INVALID,
                reason=f"The evidence behind it is not whole: {gaps[0]}",
            )
    return answer


def report_of(
    database: Database,
    events: PostgresEventStore,
    records: PostgresRecordStore,
    assessment: Assessment,
) -> dict[str, Any]:
    parts = parts_of(records, assessment)
    certificate_id = certificate.certificate_id_of(assessment)
    signed = None if certificate_id is None else records.get(assessment.org_id, assessment.project_id, UnverifiedCertificate, certificate_id)
    verification = None if signed is None else verify_certificate(database, events, records, signed, assessment.org_id, assessment.project_id)
    claims = {item.claim.value: item for item in assessment.claims}
    areas = []
    for name, claim_name in (
        ("Tools", "toolcert"),
        ("Faults", "chaosbench"),
        ("Repeats", "stability"),
        ("Claims", "receipts"),
        ("Cost", "economics"),
    ):
        claim = claims[claim_name]
        areas.append({"name": name, "claim": claim_name, "status": claim.status.value, "text": claim.headline or claim.checks[0].summary})
    if assessment.verdict is Verdict.PASS:
        reason = "Every required check was met in the recorded runs."
    else:
        open_checks = [check for claim in assessment.claims for check in claim.checks if check.status not in (Status.MET, Status.NOT_APPLICABLE)]
        reason = open_checks[0].summary if open_checks else "No result is available."
    chaos = parts["chaosbench"]
    details = chaos.get("details", {}) if isinstance(chaos, dict) else {}
    limits = assessment.limits.get("limits", assessment.limits)
    return {
        "schema_version": SCHEMA,
        "verdict": assessment.verdict.value,
        "title": f"{assessment.agent.name}, version {assessment.agent.version} "
        + ("may be released." if assessment.verdict is Verdict.PASS else "should not be released."),
        "reason": reason,
        "next": None,
        "guard": isinstance(limits, dict) and limits.get("shield") == "guard",
        "areas": areas,
        "to_add": details.get("to_add", []),
        "not_tried": details.get("not_tried", []),
        "certificate": None
        if signed is None
        else {
            "id": signed.certificate_id,
            "kind": signed.read_unverified().kind,
            "signed": verification is not None and verification.usable,
            "state": None if verification is None else verification.state.value,
            "reason": None if verification is None else verification.reason,
            "expires_at_ms": signed.read_unverified().expires_at_ms,
        },
        "directory": "",
        "assessment": assessment.to_dict(),
        "parts": parts,
    }


def revoke_certificate(
    records: PostgresRecordStore,
    org_id: str,
    project_id: str,
    certificate_id: str,
    *,
    actor_key_id: str,
    actor_label: str,
    reason: str,
) -> Revocation | None:
    signed = records.get(org_id, project_id, UnverifiedCertificate, certificate_id)
    if signed is None:
        return None
    assessment = signed.read_unverified().assessment
    found = records.get(org_id, project_id, Revocation, assessment.assessment_id)
    if found is not None:
        records.audit_only(
            org_id,
            project_id,
            actor_key_id=actor_key_id,
            actor_label=actor_label,
            action="certificate.revoked",
            subject_kind="certificate",
            subject_id=certificate_id,
            reason=reason,
            after_sha256=sha256_of(found.to_dict()),
        )
        return found
    made = Revocation(
        org_id,
        project_id,
        assessment.assessment_id,
        certificate_id,
        now_ms(),
        actor_label or actor_key_id,
        reason,
    )
    records.put_all_audited(
        org_id,
        project_id,
        [made],
        actor_key_id=actor_key_id,
        actor_label=actor_label,
        action="certificate.revoked",
        reason=reason,
        subject_kind="certificate",
        subject_id=certificate_id,
        before_sha256=sha256_of(signed.to_dict()),
    )
    return made


def observed_runs(
    events: PostgresEventStore,
    records: PostgresRecordStore,
    org_id: str,
    project_id: str,
    run_ids: Sequence[str],
) -> tuple[ObservedRun, ...]:
    found = []
    with events.snapshot(org_id, project_id) as snapshot:
        for run_id in run_ids:
            work = tuple(passport.read_work(snapshot, org_id, project_id, run_id))
            if not work or work[0].seq != 1:
                raise ContractError("run_ids", f"there is no stored run {run_id!r}")
            result = records.get(org_id, project_id, RunResult, run_id)
            found.append(ObservedRun(work, result))
    return tuple(found)


def read_drift_request(body: Mapping[str, Any]) -> tuple[str, Mapping[str, Any], Sequence[str], Mapping[str, Any] | None]:
    certificate_id = body.get("certificate_id")
    window = body.get("window")
    run_ids = body.get("run_ids", ())
    running = body.get("running")
    if not isinstance(certificate_id, str) or not certificate_id:
        raise ContractError("certificate_id", "is required")
    if not isinstance(window, dict):
        raise ContractError("window", "must be an object")
    if not isinstance(run_ids, (list, tuple)) or not all(isinstance(item, str) for item in run_ids):
        raise ContractError("run_ids", "must be a list of strings")
    if running is not None and not isinstance(running, dict):
        raise ContractError("running", "must be an object")
    return certificate_id, window, tuple(run_ids), running


def compare_stored(
    database: Database,
    events: PostgresEventStore,
    records: PostgresRecordStore,
    org_id: str,
    project_id: str,
    certificate_id: str,
    running: AgentVersion,
    window: Window,
    run_ids: Sequence[str],
) -> DriftReport | None:
    signed = records.get(org_id, project_id, UnverifiedCertificate, certificate_id)
    if signed is None:
        return None
    answer = verify_certificate(database, events, records, signed, org_id, project_id)
    if not answer.usable:
        raise ContractError("certificate", f"cannot compare with {answer.state}: {answer.reason}")
    baseline = signed.read_unverified()
    report = compare(baseline, running, observed_runs(events, records, org_id, project_id, run_ids), window)
    records.put(org_id, project_id, report)
    return report
