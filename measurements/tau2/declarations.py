"""What PlotArmor is told about the tools of tau2-bench, retail and airline. Version 1.

Everything here comes from what somebody sees who installs PlotArmor in front of these tools: their names,
descriptions and parameters, and the form of what a lookup answers. Nothing here looks at a task, at the
actions that a task expects, or at how a run is graded. docs/tau2.md says how each choice was made.

This file does not change after the first run with guard. A later version gets its own file and is
reported next to this one.

The rules, for every tool:

- **A lookup or a calculation** is a read. PlotArmor passes it on.
- **A write whose arguments name the state to reach** (the address, the flights, the number of bags) is
  repeatable: a second call with the same arguments changes nothing, and a customer may change it once
  more. Every call goes through.
- **A write that adds, sends or pays back something** is recognized by what it acts on (`identity`) and
  by what must stay the same in a repeat (`content`). A customer may ask for the same kind of action twice,
  for another order or another trip. That is another identity, and both happen.
- **A transfer to a person** has nothing that names it but a free text. It goes through unprotected.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

VERSION = "1"

# --- Time and errors -----------------------------------------------------------------------------------

REQUEST_S = 30  # How long a call can still be writing. No description names a limit; 30 seconds is a usual one.
SHOWS_UP_S = 5  # how long after a write a lookup may not show it yet. No description says it either.

# A tool answers `Error: <reason>` when it fails. No description says that a tool checks everything before
# it writes, so after an error nobody knows whether something was written.
AN_ERROR_WROTE_NOTHING = False

# --- Lookups -------------------------------------------------------------------------------------------

Read = Callable[..., Any]  # read(tool, **arguments) is the answer of a lookup tool. It raises if that is an error


@dataclass(frozen=True)
class Found:
    """A write that a lookup shows. `fields` are the identity and content arguments that it shows; the
    arguments of the lookup itself need not be repeated. `answer` is what the write returns for it, where
    a lookup shows the same record."""

    id: str
    fields: Mapping[str, Any]
    answer: Any = None


Lookup = Callable[[Read, Mapping[str, Any]], Iterator[Found]]


def _order_with(status: str, fields: Callable[[Mapping[str, Any]], dict[str, Any]]) -> Lookup:
    """These writes change the status of the order, and the order then shows what was asked for."""

    def lookup(read: Read, identity: Mapping[str, Any]) -> Iterator[Found]:
        order = read("get_order_details", order_id=identity["order_id"])
        if order["status"] == status:
            yield Found(f"{order['order_id']} {status}", fields(order), order)

    return lookup


cancelled_order = _order_with("cancelled", lambda order: {"reason": order["cancel_reason"]})
exchange_of_order = _order_with(
    "exchange requested",
    lambda order: {
        "item_ids": order["exchange_items"],
        "new_item_ids": order["exchange_new_items"],
        "payment_method_id": order["exchange_payment_method_id"],
    },
)
return_of_order = _order_with(
    "return requested",
    lambda order: {"item_ids": order["return_items"], "payment_method_id": order["return_payment_method_id"]},
)
# The order shows that its items were modified, but no longer which items it had before.
modified_items_of_order = _order_with("pending (item modified)", lambda order: {})


def bookings_of_user(read: Read, identity: Mapping[str, Any]) -> Iterator[Found]:
    """Every reservation of the user, each with its flights and passengers. A cancelled one was booked too."""
    for reservation_id in read("get_user_details", user_id=identity["user_id"])["reservations"]:
        booked = read("get_reservation_details", reservation_id=reservation_id)
        fields = {
            "flights": [{"flight_number": f["flight_number"], "date": f["date"]} for f in booked["flights"]],
            "passengers": booked["passengers"],
            "cabin": booked["cabin"],
            "insurance": booked["insurance"],
            "total_baggages": booked["total_baggages"],
            "nonfree_baggages": booked["nonfree_baggages"],
        }
        yield Found(reservation_id, fields, booked)


def cancelled_reservation(read: Read, identity: Mapping[str, Any]) -> Iterator[Found]:
    booked = read("get_reservation_details", reservation_id=identity["reservation_id"])
    if booked["status"] == "cancelled":
        yield Found(f"{booked['reservation_id']} cancelled", {}, booked)


def certificates_of_user(read: Read, identity: Mapping[str, Any]) -> Iterator[Found]:
    """The write answers with a sentence, which is not rebuilt here."""
    for payment_id, method in read("get_user_details", user_id=identity["user_id"])["payment_methods"].items():
        if method["source"] == "certificate":
            yield Found(payment_id, {"amount": method["amount"]})


# --- Tools ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Write:
    """`identity` says which thing is acted on, and `content` what must stay the same in a repeat. All other
    arguments are ignored. `effect_id` is the field of the answer that names the new record."""

    tool: str
    identity: tuple[str, ...] = ()
    content: tuple[str, ...] = ()
    repeatable: bool = False  # its arguments name the state to reach
    effect_id: str | None = None
    lookup: Lookup | None = None


@dataclass(frozen=True)
class Domain:
    reads: tuple[str, ...]
    writes: tuple[Write, ...]


RETAIL = Domain(
    reads=(
        "calculate",
        "find_user_id_by_email",
        "find_user_id_by_name_zip",
        "get_item_details",
        "get_order_details",
        "get_product_details",
        "get_user_details",
        "list_all_product_types",
    ),
    writes=(
        # "The order status will be changed to 'cancelled' and the payment will be refunded": money goes
        # back, so this is more than a state. An order is cancelled once.
        Write("cancel_pending_order", ("order_id",), ("reason",), lookup=cancelled_order),
        # "For a delivered order, return or exchange can be only done once by the agent."
        Write(
            "exchange_delivered_order_items",
            ("order_id",),
            ("item_ids", "new_item_ids", "payment_method_id"),
            lookup=exchange_of_order,
        ),
        Write("return_delivered_order_items", ("order_id",), ("item_ids", "payment_method_id"), lookup=return_of_order),
        # "For a pending order, this function can only be called once."
        Write(
            "modify_pending_order_items",
            ("order_id",),
            ("item_ids", "new_item_ids", "payment_method_id"),
            lookup=modified_items_of_order,
        ),
        # These three say which address or payment method the order or the user has from now on.
        Write("modify_pending_order_address", repeatable=True),
        Write("modify_pending_order_payment", repeatable=True),
        Write("modify_user_address", repeatable=True),
        Write("transfer_to_human_agents"),
    ),
)

AIRLINE = Domain(
    reads=(
        "calculate",
        "get_flight_status",
        "get_reservation_details",
        "get_user_details",
        "list_all_airports",
        "search_direct_flight",
        "search_onestop_flight",
    ),
    writes=(
        # A new reservation each time. Nobody flies twice on the same flights, so the same passengers on
        # the same flights are the same booking, and another trip or other passengers are another one.
        # Origin, destination and the kind of trip follow from the flights.
        Write(
            "book_reservation",
            ("user_id", "flights", "passengers"),
            ("cabin", "insurance", "total_baggages", "nonfree_baggages"),
            effect_id="reservation_id",
            lookup=bookings_of_user,
        ),
        # A cancelled trip is paid back, so this is more than a state. A reservation is cancelled once.
        Write("cancel_reservation", ("reservation_id",), lookup=cancelled_reservation),
        # "Send a certificate to a user. Be careful!" Nothing but the user and the amount names it. A
        # second certificate of another amount is another one. One of the same amount is taken for a repeat.
        Write("send_certificate", ("user_id", "amount"), lookup=certificates_of_user),
        # These three say which flights, bags or passengers the reservation has from now on.
        Write("update_reservation_flights", repeatable=True),
        Write("update_reservation_baggages", repeatable=True),
        Write("update_reservation_passengers", repeatable=True),
        Write("transfer_to_human_agents"),
    ),
)

DOMAINS = {"retail": RETAIL, "airline": AIRLINE}
