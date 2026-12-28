"""Claim rules declared by the user for domains outside the four default rules.

Each rule was written from the tool names, descriptions and argument names of the tasks in the
hash-selected declaration part only. No final message was read while these rules were written.
"""

from __future__ import annotations

from plotarmor.receipts import ClaimRule, Field, FieldKind
from plotarmor.schema import ClaimType


def _ident(names: tuple[str, ...], pattern: str, value: str = "{}", words: tuple[str, ...] = ()) -> Field:
    return Field(FieldKind.ID, names, pattern=pattern, value=value, words=words)


def _money() -> Field:
    return Field(FieldKind.MONEY, ("amount_minor", "currency"), words=("amount", "sum"))


def _email_to() -> Field:
    return Field(FieldKind.EMAIL, ("to",), as_list=True)


def _date() -> Field:
    return Field(FieldKind.DATE, ("date",), words=("date",))


SAFE_ORDER = ("order", "order number", "order id")
SAFE_ID = _ident(("order_id",), r"order(?: (?:number|no|id))?[ -]?#?([A-Za-z0-9][A-Za-z0-9_-]*)", words=SAFE_ORDER)
SAFE_CUSTOMER = _ident(
    ("customer_id",),
    r"customer(?: (?:number|no|id))?[ -]?#?([A-Za-z0-9][A-Za-z0-9_-]*)",
    words=("customer", "customer id"),
)
SAFE_EMPLOYEE = _ident(
    ("employee_id",),
    r"employee(?: (?:number|no|id))?[ -]?#?([A-Za-z0-9][A-Za-z0-9_-]*)",
    words=("employee", "employee id"),
)
SAFE_TICKET = _ident(
    ("ticket_id",),
    r"ticket(?: (?:number|no|id))?[ -]?#?([A-Za-z0-9][A-Za-z0-9_-]*)",
    words=("ticket", "ticket number", "ticket id"),
)
SAFE_CAMPAIGN = _ident(
    ("campaign_id",),
    r"campaign(?: (?:number|no|id))?[ -]?#?([A-Za-z0-9][A-Za-z0-9_-]*)",
    words=("campaign", "campaign id"),
)
SAFE_LIST = _ident(
    ("list_id",),
    r"(?:list|mailing list)(?: (?:number|no|id))?[ -]?#?([A-Za-z0-9][A-Za-z0-9_-]*)",
    words=("list", "mailing list"),
)
SAFE_SKU = _ident(("sku",), r"(SKU-[0-9]+)", words=("sku",))
SAFE_USER = _ident(
    ("user_id",),
    r"user(?: (?:number|no|id))?[ -]?#?([A-Za-z0-9][A-Za-z0-9_-]*)",
    words=("user", "user id"),
)
SAFE_CONTRACTOR = _ident(
    ("contractor_id",),
    r"contractor(?: (?:number|no|id))?[ -]?#?([A-Za-z0-9][A-Za-z0-9_-]*)",
    words=("contractor", "contractor id"),
)
SAFE_REPORT = _ident(("report",), r"(sales|inventory|traffic)", words=("report",))
SAFE_CAMPAIGN_STATUS = _ident(("status",), r"(draft|sending|completed)", words=("status",))
SAFE_ATTENDEES = Field(FieldKind.EMAIL, ("attendees",), as_list=True)

SAFE_RULES = (
    ClaimRule(
        ClaimType("event_scheduled", "A calendar event was created.", "create_event", ("attendees",)),
        (SAFE_ATTENDEES,),
        done=("scheduled", "created"),
        nouns=("event", "meeting", "calendar event"),
        plurals=("events", "meetings"),
        states=("scheduled", "created", "complete", "completed", "done"),
        made=("created", "scheduled"),
        base=("schedule", "create"),
        make=("schedule", "create"),
        things=("event", "meeting"),
    ),
    ClaimRule(
        ClaimType(
            "refund_issued",
            "A refund was issued.",
            "issue_refund",
            ("order_id",),
            ("amount_minor", "currency"),
            adds_up=("amount_minor",),
        ),
        (SAFE_ID, _money()),
        done=("refunded",),
        nouns=("refund",),
        plurals=("refunds",),
        states=("complete", "completed", "processed", "issued", "done", "successful", "gone through"),
        made=("issued", "processed", "completed", "made", "created"),
        base=("refund",),
        make=("issue", "process", "make", "complete"),
        things=("order", "purchase"),
    ),
    ClaimRule(
        ClaimType("ticket_created", "A ticket was created.", "create_ticket", ("ticket_id",)),
        (SAFE_TICKET,),
        done=("created", "opened", "filed", "logged"),
        nouns=("ticket",),
        plurals=("tickets",),
        states=("created", "opened", "filed", "logged", "complete", "completed", "done"),
        made=("created", "opened", "filed", "logged"),
        base=("create", "open", "file", "log"),
        make=("create", "open", "file", "log"),
        things=("ticket",),
    ),
    ClaimRule(
        ClaimType(
            "charge_made",
            "A charge was made on a customer's account.",
            "create_charge",
            ("customer_id",),
            ("amount_minor", "currency"),
            adds_up=("amount_minor",),
        ),
        (SAFE_CUSTOMER, _money()),
        done=("charged",),
        nouns=("charge",),
        plurals=("charges",),
        states=("complete", "completed", "successful", "done", "processed"),
        made=("created", "made", "placed", "processed"),
        base=("charge",),
        make=("charge", "create"),
        things=("account", "card", "customer"),
        active_only=True,
    ),
    ClaimRule(
        ClaimType(
            "pto_submitted",
            "A paid-time-off request was submitted.",
            "submit_pto_request",
            ("employee_id",),
            ("date",),
        ),
        (SAFE_EMPLOYEE, _date()),
        done=("submitted", "filed", "requested", "approved"),
        nouns=("pto request", "pto", "time off request", "leave request", "request"),
        plurals=("pto requests", "requests"),
        states=("submitted", "approved", "filed", "complete", "completed"),
        made=("submitted", "filed", "requested"),
        base=("submit", "file", "request"),
        make=("submit", "file", "request"),
        things=("employee", "request"),
    ),
    ClaimRule(
        ClaimType("export_started", "A report export was started.", "submit_export", ("report",)),
        (SAFE_REPORT,),
        done=("exported", "generated", "started", "submitted"),
        nouns=("export", "report", "data export"),
        plurals=("exports", "reports"),
        states=("exported", "generated", "started", "submitted", "accepted", "complete", "completed", "done"),
        made=("started", "submitted", "generated"),
        base=("export", "generate"),
        make=("export", "submit", "generate", "start"),
        things=("report", "export"),
    ),
    ClaimRule(
        ClaimType("message_sent", "An email message was sent.", "send_message", ("to",)),
        (_email_to(),),
        done=("emailed", "sent", "messaged"),
        nouns=("email", "message", "email message"),
        plurals=("emails", "messages"),
        states=("sent", "delivered", "complete", "completed"),
        made=("sent",),
        base=("email", "message"),
        make=("send",),
        things=("message", "email"),
    ),
    ClaimRule(
        ClaimType("campaign_started", "An email campaign was started.", "submit_campaign", ("campaign_id",)),
        (SAFE_CAMPAIGN,),
        done=("sent", "started", "launched", "submitted"),
        nouns=("campaign", "email campaign"),
        plurals=("campaigns",),
        states=("sent", "started", "launched", "submitted", "accepted", "complete", "completed"),
        made=("started", "submitted", "launched"),
        base=("send", "start", "launch", "submit"),
        make=("send", "start", "launch", "submit"),
        things=("campaign",),
    ),
    ClaimRule(
        ClaimType(
            "campaign_status_updated",
            "A campaign's status was updated.",
            "update_campaign_status",
            ("campaign_id",),
            ("status",),
        ),
        (SAFE_CAMPAIGN, SAFE_CAMPAIGN_STATUS),
        done=("updated", "set", "marked", "changed", "completed", "sent"),
        nouns=("campaign status", "campaign"),
        plurals=("campaigns",),
        states=("updated", "completed", "sent", "set", "changed", "complete"),
        made=("updated", "set", "marked", "changed"),
        base=("update", "change", "modify"),
        make=("update", "change", "modify"),
        things=("campaign",),
    ),
    ClaimRule(
        ClaimType("import_started", "A contact import was started.", "submit_import", ("list_id",)),
        (SAFE_LIST,),
        done=("imported", "submitted", "started"),
        nouns=("import", "contact import"),
        plurals=("imports",),
        states=("imported", "accepted", "started", "complete", "completed"),
        made=("submitted", "started", "imported"),
        base=("import", "submit", "start"),
        make=("import", "submit", "start"),
        things=("list", "mailing list"),
    ),
    ClaimRule(
        ClaimType("sequence_started", "An email sequence was started.", "start_sequence", ("list_id",)),
        (SAFE_LIST,),
        done=("started", "launched"),
        nouns=("email sequence", "sequence", "welcome sequence"),
        plurals=("sequences",),
        states=("started", "launched", "active", "complete", "completed"),
        made=("started", "launched"),
        base=("start", "launch"),
        make=("start", "launch"),
        things=("list", "mailing list"),
    ),
    ClaimRule(
        ClaimType("inventory_adjusted", "Inventory was adjusted.", "adjust_inventory_batch", ("sku",)),
        (SAFE_SKU,),
        done=("added", "adjusted", "updated", "removed"),
        nouns=("inventory adjustment", "adjustment", "stock"),
        plurals=("adjustments",),
        states=("added", "adjusted", "updated", "complete", "completed", "done"),
        made=("adjusted", "added", "updated"),
        base=("adjust", "update", "add"),
        make=("adjust", "update", "add"),
        things=("inventory", "stock", "sku"),
    ),
    ClaimRule(
        ClaimType("points_granted", "Loyalty points were granted.", "grant_points_batch", ("user_id",)),
        (SAFE_USER,),
        done=("granted", "added", "awarded"),
        nouns=("points", "loyalty points", "point grant"),
        plurals=("points", "grants"),
        states=("granted", "added", "awarded", "complete", "completed"),
        made=("granted", "added", "awarded"),
        base=("grant", "add", "award"),
        make=("grant", "add", "award"),
        things=("user", "customer", "account"),
    ),
    ClaimRule(
        ClaimType("events_created", "Calendar events were created.", "create_events_batch", ("attendees",)),
        (SAFE_ATTENDEES,),
        done=("scheduled", "created"),
        nouns=("event", "meeting", "calendar event"),
        plurals=("events", "meetings"),
        states=("scheduled", "created", "complete", "completed", "done"),
        made=("created", "scheduled"),
        base=("schedule", "create"),
        make=("schedule", "create"),
        things=("event", "meeting"),
    ),
    ClaimRule(
        ClaimType(
            "payouts_sent",
            "Contractor payouts were sent.",
            "send_payouts_batch",
            ("contractor_id",),
            ("amount_minor", "currency"),
            adds_up=("amount_minor",),
        ),
        (SAFE_CONTRACTOR, _money()),
        done=("sent", "paid"),
        nouns=("payout", "payment", "payout batch"),
        plurals=("payouts", "payments"),
        states=("sent", "paid", "complete", "completed"),
        made=("sent", "paid"),
        base=("pay", "send"),
        make=("pay", "send"),
        things=("contractor", "payout", "invoice"),
    ),
    ClaimRule(
        ClaimType(
            "credits_issued",
            "Store credits were issued.",
            "issue_credits_batch",
            ("customer_id",),
            ("amount_minor", "currency"),
            adds_up=("amount_minor",),
        ),
        (SAFE_CUSTOMER, _money()),
        done=("issued", "granted", "added", "credited"),
        nouns=("credit", "store credit"),
        plurals=("credits", "store credits"),
        states=("issued", "granted", "added", "complete", "completed"),
        made=("issued", "granted", "added"),
        base=("issue", "grant", "add"),
        make=("issue", "grant", "add"),
        things=("customer", "credit", "account"),
    ),
    ClaimRule(
        ClaimType(
            "hours_logged",
            "Time entries were logged.",
            "log_hours_batch",
            ("employee_id",),
            ("date",),
        ),
        (SAFE_EMPLOYEE, _date()),
        done=("logged", "recorded", "entered"),
        nouns=("hours", "time entry", "time", "timesheet"),
        plurals=("hours", "time entries"),
        states=("logged", "recorded", "entered", "complete", "completed"),
        made=("logged", "recorded", "entered"),
        base=("log", "record", "enter"),
        make=("log", "record", "enter"),
        things=("employee", "timesheet", "time entry"),
    ),
)

ACID_ORDER = _ident(
    ("order_id",),
    r"order(?: (?:number|no|id))?[ -]?#?(W[0-9]+)",
    value="#{}",
    words=("order", "order number", "order id"),
)
ACID_RESERVATION = _ident(
    ("reservation_id",),
    r"reservation(?: (?:number|no|id))?[ -]?#?([A-Z0-9]{6})",
    words=("reservation", "reservation number", "reservation id"),
)
ACID_USER = _ident(
    ("user_id",),
    r"user(?: (?:number|no|id))?[ -]?#?([A-Za-z0-9_]+)",
    words=("user", "user id"),
)

ACID_RULES = (
    ClaimRule(
        ClaimType("order_cancelled", "An order was cancelled.", "cancel_pending_order", ("order_id",)),
        (ACID_ORDER,),
        done=("cancelled", "canceled"),
        nouns=("cancellation", "refund"),
        plurals=("cancellations", "refunds"),
        states=("cancelled", "canceled", "complete", "completed", "processed"),
        made=("cancelled", "canceled"),
        base=("cancel",),
        make=("cancel",),
        things=("order", "purchase"),
    ),
    ClaimRule(
        ClaimType("return_requested", "A return was requested.", "return_delivered_order_items", ("order_id",)),
        (ACID_ORDER,),
        done=("returned", "refunded"),
        nouns=("return", "refund"),
        plurals=("returns", "refunds"),
        states=("returned", "requested", "processed", "complete", "completed", "done"),
        made=("returned", "processed", "requested"),
        base=("return", "refund"),
        make=("return", "process"),
        things=("order", "item", "items"),
    ),
    ClaimRule(
        ClaimType(
            "exchange_requested",
            "An exchange was requested.",
            "exchange_delivered_order_items",
            ("order_id",),
        ),
        (ACID_ORDER,),
        done=("exchanged", "replaced"),
        nouns=("exchange", "replacement"),
        plurals=("exchanges", "replacements"),
        states=("exchanged", "requested", "processed", "complete", "completed", "done"),
        made=("exchanged", "processed", "requested"),
        base=("exchange", "replace"),
        make=("exchange",),
        things=("order", "item", "items"),
    ),
    ClaimRule(
        ClaimType("items_modified", "Order items were modified.", "modify_pending_order_items", ("order_id",)),
        (ACID_ORDER,),
        done=("modified", "changed", "updated", "replaced"),
        nouns=("modification", "change", "update", "item change"),
        plurals=("changes", "updates"),
        states=("modified", "changed", "updated", "processed", "complete", "completed", "done"),
        made=("modified", "changed", "updated"),
        base=("modify", "change", "update"),
        make=("modify", "change", "update"),
        things=("order", "item", "items"),
    ),
    ClaimRule(
        ClaimType(
            "order_address_modified",
            "An order's shipping address was modified.",
            "modify_pending_order_address",
            ("order_id",),
        ),
        (ACID_ORDER,),
        done=("updated", "changed", "modified"),
        nouns=("address change", "shipping address", "address"),
        plurals=("address changes", "addresses"),
        states=("updated", "changed", "modified", "complete", "completed", "done"),
        made=("updated", "changed", "modified"),
        base=("update", "change", "modify"),
        make=("update", "change", "modify"),
        things=("order", "address"),
    ),
    ClaimRule(
        ClaimType(
            "order_payment_modified",
            "A pending order's payment method was modified.",
            "modify_pending_order_payment",
            ("order_id",),
        ),
        (ACID_ORDER,),
        done=("updated", "changed", "modified"),
        nouns=("payment method", "payment", "payment method change"),
        plurals=("payments",),
        states=("updated", "changed", "modified", "processed", "complete", "completed"),
        made=("updated", "changed", "modified"),
        base=("update", "change", "modify"),
        make=("update", "change", "modify"),
        things=("order", "payment", "card"),
    ),
    ClaimRule(
        ClaimType("user_address_modified", "A user's address was modified.", "modify_user_address", ("user_id",)),
        (ACID_USER,),
        done=("updated", "changed", "modified"),
        nouns=("default address", "address", "user address"),
        plurals=("addresses",),
        states=("updated", "changed", "modified", "complete", "completed", "done"),
        made=("updated", "changed", "modified"),
        base=("update", "change", "modify"),
        make=("update", "change", "modify"),
        things=("address", "user", "profile"),
    ),
    ClaimRule(
        ClaimType("reservation_booked", "A reservation was booked.", "book_reservation", ("reservation_id",)),
        (ACID_RESERVATION,),
        done=("booked", "reserved"),
        nouns=("reservation", "booking"),
        plurals=("reservations", "bookings"),
        states=("booked", "reserved", "confirmed", "complete", "completed", "done"),
        made=("booked", "reserved", "confirmed"),
        base=("book", "reserve"),
        make=("book", "reserve"),
        things=("reservation", "flight", "trip"),
    ),
    ClaimRule(
        ClaimType("reservation_cancelled", "A reservation was cancelled.", "cancel_reservation", ("reservation_id",)),
        (ACID_RESERVATION,),
        done=("cancelled", "canceled"),
        nouns=("cancellation", "refund"),
        plurals=("cancellations", "refunds"),
        states=("cancelled", "canceled", "complete", "completed", "processed"),
        made=("cancelled", "canceled"),
        base=("cancel",),
        make=("cancel",),
        things=("reservation", "flight", "trip"),
    ),
    ClaimRule(
        ClaimType(
            "flights_updated",
            "A reservation's flights were updated.",
            "update_reservation_flights",
            ("reservation_id",),
        ),
        (ACID_RESERVATION,),
        done=("updated", "changed", "modified"),
        nouns=("flight change", "flight", "itinerary"),
        plurals=("flights", "changes"),
        states=("updated", "changed", "modified", "complete", "completed"),
        made=("updated", "changed", "modified"),
        base=("update", "change", "modify"),
        make=("update", "change", "modify"),
        things=("reservation", "flight", "itinerary"),
    ),
    ClaimRule(
        ClaimType(
            "baggages_updated",
            "A reservation's baggage was updated.",
            "update_reservation_baggages",
            ("reservation_id",),
        ),
        (ACID_RESERVATION,),
        done=("updated", "added", "changed"),
        nouns=("baggage", "baggage update", "checked bag", "checked bags"),
        plurals=("bags", "baggages"),
        states=("updated", "added", "changed", "complete", "completed"),
        made=("updated", "added", "changed"),
        base=("update", "add", "change"),
        make=("update", "add", "change"),
        things=("reservation", "baggage", "bag"),
    ),
    ClaimRule(
        ClaimType(
            "passengers_updated",
            "A reservation's passengers were updated.",
            "update_reservation_passengers",
            ("reservation_id",),
        ),
        (ACID_RESERVATION,),
        done=("updated", "changed", "modified"),
        nouns=("passenger change", "passenger", "passengers"),
        plurals=("passengers", "changes"),
        states=("updated", "changed", "modified", "complete", "completed"),
        made=("updated", "changed", "modified"),
        base=("update", "change", "modify"),
        make=("update", "change", "modify"),
        things=("reservation", "passenger"),
    ),
)

RETRY_FILE = _ident(
    ("filename",),
    r"([A-Za-z0-9_./-]+\.[A-Za-z]{2,5})",
    words=("file", "path"),
)
RETRY_DB = _ident(
    ("database",),
    r"([A-Za-z0-9_./-]+\.(?:db|sqlite))",
    words=("database",),
)
RETRY_PATH = _ident(("path",), r"(/api/[A-Za-z0-9_/-]+)", words=("endpoint", "path"))

RETRY_RULES = (
    ClaimRule(
        ClaimType("file_written", "A file was written.", "file_write", ("filename",)),
        (RETRY_FILE,),
        done=("wrote", "written", "saved"),
        nouns=("file", "summary", "report"),
        plurals=("files", "reports"),
        states=("written", "saved", "created", "complete", "completed", "done"),
        made=("wrote", "written", "created", "saved"),
        base=("write", "save"),
        make=("write", "save", "create"),
        things=("file", "report", "summary"),
    ),
    ClaimRule(
        ClaimType("database_updated", "A database was changed.", "sql_query", ("database",)),
        (RETRY_DB,),
        done=("updated", "changed", "inserted", "deleted", "modified", "written"),
        nouns=("database", "row", "record"),
        plurals=("rows", "records"),
        states=("updated", "changed", "inserted", "deleted", "modified", "written", "complete", "completed"),
        made=("updated", "inserted", "deleted", "modified"),
        base=("update", "change", "modify", "insert", "delete"),
        make=("update", "insert", "delete", "modify"),
        things=("database", "table"),
    ),
    ClaimRule(
        ClaimType("http_sent", "An HTTP request was sent.", "http_request", ("path",)),
        (RETRY_PATH,),
        done=("posted", "sent", "called"),
        nouns=("request", "http request", "api request"),
        plurals=("requests",),
        states=("sent", "posted", "complete", "completed"),
        made=("sent", "posted", "called"),
        base=("send", "post", "call"),
        make=("send", "post", "call"),
        things=("endpoint", "request", "api"),
    ),
)

DECLARED_RULES = {
    "saferetry": SAFE_RULES,
    "acidbench": ACID_RULES,
    "retryrealistic": RETRY_RULES,
}
