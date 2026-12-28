"""What somebody should be told about. These are records only: PlotArmor sends nothing."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from plotarmor.contract import Status
from plotarmor.schema import (
    AgentVersion,
    ContractError,
    DriftReport,
    Verification,
    VerificationState,
    sha256_of,
)
from plotarmor.schema.base import Record, Sha256

WARN_BEFORE_MS = 14 * 24 * 60 * 60 * 1000


class AlertKind(StrEnum):
    DRIFT = "drift"  # a check of the drift report is not met
    NOT_ASSESSED = "not_assessed"  # nobody can say whether something drifted
    NO_BASELINE = "no_baseline"  # none, or one that is not usable any more
    EXPIRES_SOON = "expires_soon"


@dataclass(frozen=True, slots=True)
class Alert(Record):
    """`topic` is the same for the same problem in later windows, so that a sender can tell people
    once and not every hour. `check` and `subject` name the check of the drift report."""

    alert_id: str
    topic: Sha256
    org_id: str
    project_id: str
    kind: AlertKind
    agent: AgentVersion
    summary: str
    at_ms: int
    certificate_id: str | None = None
    report_id: str | None = None
    check: str | None = None
    subject: str | None = None
    schema_version: Literal["plotarmor.alert/v1"] = "plotarmor.alert/v1"


def alerts(
    org_id: str,
    project_id: str,
    agent: AgentVersion,
    at_ms: int,
    baseline: Verification | None,
    report: DriftReport | None,
) -> tuple[Alert, ...]:
    """The alerts for one window. `report` is None when there was nothing to compare with."""
    if report is not None and (report.org_id, report.project_id, report.running) != (org_id, project_id, agent):
        raise ContractError("report", "is about another project or agent version")

    def alert(
        kind: AlertKind, summary: str, check: str | None = None, subject: str | None = None, about: object = None
    ) -> Alert:
        certificate_id = report.certificate_id if report else baseline.certificate_id if baseline else None
        topic = sha256_of(
            [org_id, project_id, kind.value, agent.name, agent.version, certificate_id, check, subject, about]
        )
        report_id = report.report_id if report else None
        alert_id = f"alert-{sha256_of([topic, at_ms])[:32]}"
        return Alert(
            alert_id, topic, org_id, project_id, kind, agent, summary, at_ms, certificate_id, report_id,
            check, subject,
        )  # fmt: skip

    out = []
    if baseline is None:
        text = f"{agent.name} {agent.version} runs in production and was never assessed with PASS or WARN."
        out.append(alert(AlertKind.NO_BASELINE, text))
    elif not baseline.usable:
        state = baseline.state.value
        out.append(alert(AlertKind.NO_BASELINE, f"The certificate cannot be used. {baseline.reason}", about=state))
    elif baseline.expires_at_ms is not None and baseline.expires_at_ms - at_ms <= WARN_BEFORE_MS:
        days = max(0, (baseline.expires_at_ms - at_ms) // (24 * 60 * 60 * 1000))
        what = "certificate" if baseline.state is VerificationState.VALID else "baseline"
        text = f"The {what} of {agent.name} {agent.version} expires in {days} days."
        out.append(alert(AlertKind.EXPIRES_SOON, text))
    for check in report.checks if report else ():
        # The value is part of the topic: a second change of the model is news.
        if check.status is Status.NOT_MET:
            same = check.measured if check.check != "drift.behavior" else None
            out.append(alert(AlertKind.DRIFT, check.summary, check.check, check.subject, same))
        elif check.status in (Status.NOT_ASSESSED, Status.INCONCLUSIVE):
            out.append(alert(AlertKind.NOT_ASSESSED, check.summary, check.check, check.subject))
    return tuple(out)
