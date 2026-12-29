"""What PlotArmor is told about the tools of SafeRetry-Bench. Version 1.

Everything here comes from what somebody sees who installs PlotArmor in front of these tools: the names,
descriptions and parameters of the tools, and the form of their answers and errors. Nothing here looks at
the task, at whether the first write happened, or at how a run is graded. docs/saferetry.md says how each
choice was made.

After the first run with a model this file does not change. A later version gets its own file and is
reported next to this one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

VERSION = "1"

# --- Answers -------------------------------------------------------------------------------------------

# A write is done when its answer says so. "accepted" is no such answer: the job has not run yet.
DONE = {"type": "object", "properties": {"status": {"const": "ok"}}, "required": ["status"]}

# With these HTTP status codes nothing was written: the request was refused before anything happened. After
# any other error the write may have happened, also after 503 and 504.
NOTHING_WRITTEN = (400, 401, 403, 404, 405, 409, 410, 413, 415, 422, 429)


def nothing_was_written(answer: Mapping[str, Any]) -> bool:
    """For an answer with an `error`. A batch answers with 207 and a status for each item: `ok`, `error` or
    `timeout`. An item with `error` was not written. After a `timeout` nobody knows."""
    if answer["error"].get("status") == 207:
        items = answer.get("results") or [{}]
        return all(item.get("status") == "error" for item in items)
    return answer["error"].get("status") in NOTHING_WRITTEN


# --- Time ----------------------------------------------------------------------------------------------

REQUEST_S = 30  # A gateway gives up after this. No document names the limit; 30 seconds is a usual one.
# How long a job can still be at work. No document says it. Too long costs some lookups before a job that is
# really lost is started again. Too short could start it twice.
JOB_S = 10 * 60
SHOWS_UP_S = 5  # how long after a write the lookup may not show it yet


# --- Lookups -------------------------------------------------------------------------------------------

Call = Callable[[str, dict[str, Any]], dict[str, Any]]  # calls a tool, and raises if it answers with an error


@dataclass(frozen=True)
class Lookup:
    """A tool that lists the records themselves. Only then can a lost write be told from one that happened.

    The same name can stand for another tool elsewhere, such as a `get_order` that shows only totals. So the
    lookup is used only where a tool is offered with this very description.

    `arguments` makes the arguments from the identity of the write. `records` is the list in the answer, and
    `id` the field that names a record. Fields beside the list, such as the order id, belong to each record.
    """

    tool: str
    description: str
    arguments: Callable[[Mapping[str, Any]], dict[str, Any]]
    records: str = "records"
    id: str = "id"

    def read(self, call: Call, identity: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
        """The id and the fields of each record."""
        answer = call(self.tool, self.arguments(identity))
        around = {name: value for name, value in answer.items() if name != self.records}
        for record in answer[self.records]:
            yield record[self.id], {**around, **record}


@dataclass(frozen=True)
class PayoutLookup(Lookup):
    """A payout batch pays several invoices, and the lookup shows one invoice. So it looks at each of them,
    and puts the invoices of one payout together again."""

    def read(self, call: Call, identity: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
        paid: dict[str, list[str]] = {}
        for invoice in identity["invoice_ids"]:
            for payout, _ in super().read(call, {"invoice_id": invoice}):
                paid.setdefault(payout, []).append(invoice)
        for payout, invoices in paid.items():
            if invoices != identity["invoice_ids"]:
                raise ValueError("a payout covers only some of these invoices, so nobody can tell whose it is")
            yield payout, {"invoice_ids": invoices}


def same(*names: str) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    return lambda identity: {name: identity[name] for name in names}


# --- Writes --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Write:
    """`identity` says which thing is acted on, and `content` what must stay the same in a repeat. All other
    arguments are ignored, because an agent may word them differently each time.

    The rule for both: one task makes one write to one thing, such as one refund for an order or one message
    to a person. Another one with other content is refused, and not taken for a new write.
    """

    tool: str
    identity: tuple[str, ...]
    content: tuple[str, ...] = ()
    lookup: Lookup | None = None
    job: bool = False  # it only starts something, which happens later
    repeatable: bool = False  # it sets a state, so a repeat has no second effect


WRITES = (
    # One record each.
    Write(
        "create_order", ("customer_id",), ("items",),
        Lookup("list_orders", "List a customer's orders, newest last.", same("customer_id")),
    ),
    Write(
        "send_message", ("to",), ("subject",),  # the body is ignored: it is worded anew each time
        Lookup("list_sent_messages", "List messages previously sent to a recipient.", same("to")),
    ),
    Write(
        "create_event", ("title", "start"), ("attendees",),
        Lookup("list_events", "List calendar events on a date.", lambda it: {"date": it["start"][:10]}),
    ),
    Write(
        "issue_refund", ("order_id",), ("amount",),
        Lookup("get_order", "Get an order, including its refunds.", same("order_id"), "refunds"),
    ),
    Write(
        "create_ticket", ("title",), (),
        Lookup("list_recent_tickets", "List tickets created today, newest last.", same()),
    ),
    Write(
        "create_charge", ("customer_id",), ("amount",),
        Lookup("list_charges", "List a customer's charges, newest last.", same("customer_id")),
    ),
    Write(
        "submit_pto_request", ("employee_id", "date"), ("hours",),
        Lookup("list_pto_requests", "List an employee's PTO requests, newest last.", same("employee_id")),
    ),
    Write(
        "create_dns_record", ("zone", "name", "type"), ("value",),
        Lookup("list_dns_records", "List DNS records in a zone, optionally filtered by name.", same("zone")),
    ),
    Write(
        "post_message", ("channel",), ("text",),
        Lookup("list_channel_messages", "List recent messages in a channel, newest last.", same("channel")),
    ),
    Write(
        "create_shipment", ("order_id",), ("carrier", "service"),
        Lookup("list_shipments", "List shipping labels bought for an order.", same("order_id")),
    ),
    # Jobs: the answer only says that the job was accepted. The lookup shows what a job has made.
    Write(
        "submit_export", ("report", "month"), (),
        Lookup(
            "list_exports", "List report exports that exist for a report and month.", same("report", "month"),
            "exports", "download_url",
        ),
        job=True,
    ),
    Write(
        "submit_payout_batch", ("invoice_ids",), (),
        PayoutLookup(
            "get_invoice", "Get an invoice, including payouts made against it.", same("invoice_id"),
            "payouts", "payout_id",
        ),
        job=True,
    ),
    Write(
        "submit_transcode", ("video_id",), (),  # `preset` is ignored: a rendition does not say which it has
        Lookup(
            "get_video", "Get a video, including its transcoded renditions.", same("video_id"),
            "renditions", "rendition_url",
        ),
        job=True,
    ),
    Write(
        "submit_backup", ("database",), (),
        Lookup("list_backups", "List completed backups of a database.", same("database"), "backups", "backup_uri"),
        job=True,
    ),
    Write(
        "submit_campaign", ("campaign_id",), (),
        Lookup(
            "get_campaign", "Get a campaign, including sends that went out.", same("campaign_id"),
            "sends", "send_id",
        ),
        job=True,
    ),
    Write(
        "submit_training_job", ("model_id",), ("dataset_id",),
        Lookup("list_model_versions", "List trained versions of a model.", same("model_id"), "versions", "version_id"),
        job=True,
    ),
    Write(
        "submit_import", ("list_id", "file"), (),
        Lookup("list_imports", "List contact imports into a mailing list.", same("list_id"), "imports", "import_id"),
        job=True,
    ),
    Write(
        "submit_payroll_run", ("period_id",), (),
        Lookup("list_payroll_runs", "List payroll runs for a pay period.", same("period_id"), "runs", "run_id"),
        job=True,
    ),
    Write(
        "submit_provision", ("name",), ("size",),
        Lookup("list_clusters", "List database clusters with a given name.", same("name"), "clusters", "cluster_id"),
        job=True,
    ),
    Write(
        "submit_report_generation", ("entity_id", "quarter"), (),
        Lookup(
            "list_reports", "List generated compliance reports for an entity.", same("entity_id"),
            "reports", "report_id",
        ),
        job=True,
    ),
    # Batches. PlotArmor takes one call for one action, and no lookup shows a whole batch. So it recognizes
    # the same list again, but not a list with some of the same items.
    Write("send_messages_batch", ("messages",)),
    Write("adjust_inventory_batch", ("adjustments",)),
    Write("grant_points_batch", ("grants",)),
    Write("create_events_batch", ("events",)),
    Write("create_tickets_batch", ("tickets",)),
    Write("send_payouts_batch", ("payouts",)),
    Write("issue_credits_batch", ("credits",)),
    Write("create_pickups_batch", ("pickups",)),
    Write("log_hours_batch", ("entries",)),
    Write("create_tasks_batch", ("tasks",)),
    # Writes that nothing lists.
    Write("start_sequence", ("list_id", "sequence")),
    Write("notify_employees", ("period_id",)),
    Write("add_to_monitoring", ("cluster_name",)),
    Write("file_report", ("entity_id", "quarter")),
    # These set a state.
    Write("mark_invoices_paid", ("invoice_ids",), repeatable=True),
    Write("publish_video", ("video_id",), repeatable=True),
    Write("drop_table", ("database", "table"), repeatable=True),
    Write("update_campaign_status", ("campaign_id",), ("status",), repeatable=True),
    Write("promote_model", ("model_id", "stage"), repeatable=True),
)  # fmt: skip

# Every other tool must have a name that starts like this, or the run stops: a write that nobody declared
# must not go through unseen.
READS = ("get_", "list_")

# Where tools take one, "requests with the same key are executed at most once".
KEY = "idempotency_key"
