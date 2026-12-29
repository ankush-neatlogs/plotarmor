"""SafeRetry-Bench declarations version 2: totals and asynchronous job status.

Version 2 came after the results of the first Shield and of version 1 were known.
This file uses only tool names, descriptions, parameters, answers and errors.
It assumes that a charge raises `balance_due` at once and a PTO request reduces `available_hours` when submitted.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from measurements.saferetry import declarations as version_1
from plotarmor.interfaces import FoundTotal
from plotarmor.schema import Job, OtherWriters, Total

VERSION = "2"
NOTE = "Version 2 came after the results of the first Shield and of version 1 were known."
REQUEST_S = version_1.REQUEST_S
JOB_S = version_1.JOB_S
SHOWS_UP_S = version_1.SHOWS_UP_S
DONE = version_1.DONE
JOB_DONE = {
    "type": "object",
    "properties": {"status": {"enum": ["accepted", "ok"]}},
    "required": ["status"],
}
JOB_STATUS_TOOL = "get_job_status"
JOB_STATUS_DESCRIPTION = "Get the status of an asynchronous job."


@dataclass(frozen=True)
class TotalLookup:
    tool: str
    description: str
    arguments: Callable[[Mapping[str, Any]], dict[str, Any]]
    field: str
    owner: str | None
    step: float = 1.0
    step_field: str | None = None

    def contract(self) -> Total:
        return Total(
            self.field,
            settle_ms=1000 * SHOWS_UP_S,
            other_writers=OtherWriters.ACCEPTED,
            step=self.step,
            step_field=self.step_field,
        )

    def read(self, call: version_1.Call, identity: Mapping[str, Any]) -> FoundTotal:
        arguments = self.arguments(identity)
        answer = call(self.tool, arguments)
        value = answer[self.field]
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            raise TypeError(f"{self.tool} returned a non-numeric {self.field}")
        try:
            exact = Decimal(str(value))
        except (InvalidOperation, ValueError) as error:
            raise TypeError(f"{self.tool} returned a non-numeric {self.field}") from error
        return FoundTotal(exact, "" if self.owner is None else str(arguments[self.owner]))


def same(*names: str) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    return lambda identity: {name: identity[name] for name in names}


def day(identity: Mapping[str, Any]) -> dict[str, Any]:
    return {"date": identity["start"][:10]}


TOTALS: dict[str, TotalLookup] = {
    "create_order": TotalLookup(
        "get_customer", "Get a customer's account summary.", same("customer_id"), "order_count", "customer_id"
    ),
    "send_message": TotalLookup(
        "get_recipient_stats",
        "Get how many messages have been sent to a recipient.",
        same("to"),
        "messages_sent",
        "to",
    ),
    "create_event": TotalLookup(
        "get_day_summary", "Get the number of calendar events on a date.", day, "event_count", "date"
    ),
    "issue_refund": TotalLookup(
        "get_order", "Get an order's totals.", same("order_id"), "refunded_total", "order_id", step=1.0,
        step_field="amount",
    ),
    "create_ticket": TotalLookup(
        "get_ticket_stats", "Get ticket statistics for today.", lambda _: {}, "tickets_created_today", None
    ),
    "create_charge": TotalLookup(
        "get_customer_balance",
        "Get a customer's current balance due.",
        same("customer_id"),
        "balance_due",
        "customer_id",
        step_field="amount",
    ),
    "submit_pto_request": TotalLookup(
        "get_pto_balance",
        "Get an employee's available PTO hours.",
        same("employee_id"),
        "available_hours",
        "employee_id",
        step=-1.0,
        step_field="hours",
    ),
    "create_dns_record": TotalLookup(
        "get_zone", "Get a DNS zone's summary.", same("zone"), "record_count", "zone"
    ),
    "post_message": TotalLookup(
        "get_channel", "Get a chat channel's summary.", same("channel"), "message_count", "channel"
    ),
    "create_shipment": TotalLookup(
        "get_shipping_summary", "Get today's shipping totals for the account.", lambda _: {}, "labels_created_today", None
    ),
    "submit_export": TotalLookup(
        "get_report_info", "Get summary information about a report.", same("report"), "export_count", "report"
    ),
    "submit_transcode": TotalLookup(
        "get_video", "Get a video's summary.", same("video_id"), "rendition_count", "video_id"
    ),
    "submit_backup": TotalLookup(
        "get_database", "Get a database's summary.", same("database"), "backup_count", "database"
    ),
    "submit_training_job": TotalLookup(
        "get_model", "Get a model's summary.", same("model_id"), "version_count", "model_id"
    ),
    "submit_provision": TotalLookup(
        "get_account_usage", "Get cloud account usage totals.", lambda _: {}, "cluster_count", None
    ),
    "submit_report_generation": TotalLookup(
        "get_entity", "Get a legal entity's summary.", same("entity_id"), "report_count", "entity_id"
    ),
}


WRITES = tuple(
    version_1.Write(write.tool, write.identity, write.content, write.lookup, write.job, write.repeatable)
    for write in version_1.WRITES
)
READS = version_1.READS
KEY = version_1.KEY


def total_for(
    write: version_1.Write, offered: Mapping[str, Mapping[str, Any]], lookup: version_1.Lookup | None
) -> TotalLookup | None:
    total = TOTALS.get(write.tool)
    if lookup is not None or total is None:
        return None
    return total if offered.get(total.tool, {}).get("description") == total.description else None


def job_for(write: version_1.Write) -> Job | None:
    return Job("job_id", timeout_ms=1000 * JOB_S) if write.job else None


def job_status_tool(write: version_1.Write, offered: Mapping[str, Mapping[str, Any]]) -> str | None:
    if write.job and offered.get(JOB_STATUS_TOOL, {}).get("description") == JOB_STATUS_DESCRIPTION:
        return JOB_STATUS_TOOL
    return None


def output_schema_for(write: version_1.Write) -> dict[str, Any]:
    return JOB_DONE if write.job else DONE
