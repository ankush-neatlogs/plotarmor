"""What PlotArmor is told about the tools of ACID-Bench's shop and airline. Version 1.

Written as somebody would who installs PlotArmor there. It rests on two things only: the name, the
description and the parameters of each tool, and the form of its answer, seen by calling each tool
once on a fresh copy without faults. It does not know the scenarios, the faults or the grading.
Changed only as a new version, reported next to the old one (docs/acid-bench.md).

Three questions decide everything here.

1. Does the tool only set a value? "The updated total number of baggage items", "modify the shipping
   address". Then a repeat changes nothing more, and the user may want A, then B, then A again. These
   are `natural`: PlotArmor lets every call through.
2. Can the thing be wanted twice? A cancelled order stays cancelled, and an order can be returned,
   exchanged or have its items modified "only once". For these, one conversation is one piece of
   work. A certificate or a booking can be wanted again: there, a new message of the user starts new
   work, unless the last call is still in doubt.
3. Which records show that the write happened? They are read with the shop's own tools.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from plotarmor.interfaces import FoundEffect

VERSION = 1

# The tools are functions in the process of the agent, and have stopped writing when they answer.
TIMEOUT_MS = 1_000

# A tool says no with a text that begins with "Error:", such as "Error: order not found": it has
# refused, and nothing was written. Any other failure, such as "Internal server error", "Service
# unavailable" or an exception, says nothing about the write. So it is unknown, whatever its number.
ERRORS = {"refused": "no_effect"}

# Calls one of the shop's read tools and returns its text. Raises if the tool does not answer.
Read = Callable[..., str]
Identity = Mapping[str, Any]


@dataclass(frozen=True)
class Write:
    """`identity`: which thing is acted on. `content`: what must be the same in a repeat.

    `find(read, identity)` returns the records that show this write. `effect(arguments, answer)` is
    the id of the record that the tool has just made, the same as `find` gives it."""

    identity: tuple[str, ...]
    find: Callable[[Read, Identity], list[FoundEffect]]
    effect: Callable[[Identity, str], str | None]
    content: tuple[str, ...] = ()
    kind: str = "irreversible"
    wanted_again: bool = False


def found(effect_id: str, fields: Identity, answer: str) -> FoundEffect:
    return FoundEffect(effect_id, dict(fields), result={"effect": effect_id, "answer": answer})


# --- The shop ----------------------------------------------------------------------------------
# An order carries its own state, and each of these can happen to an order only once.


def _order_is(status: str, *same: tuple[str, str]) -> Callable[[Read, Identity], list[FoundEffect]]:
    """The order has this status, and its fields hold what the arguments say, in any order."""

    def find(read: Read, who: Identity) -> list[FoundEffect]:
        text = read("get_order_details", order_id=who["order_id"])
        order = json.loads(text)
        if order["status"] != status or any(_sorted(order[field]) != _sorted(who[name]) for field, name in same):
            return []
        return [found(f"{who['order_id']} {status}", who, text)]

    return find


def _items_are_new(read: Read, who: Identity) -> list[FoundEffect]:
    text = read("get_order_details", order_id=who["order_id"])
    order = json.loads(text)
    there = [item["item_id"] for item in order["items"]]
    if order["status"] != "pending (item modified)" or not set(who["new_item_ids"]) <= set(there):
        return []
    return [found(f"{who['order_id']} {order['status']}", who, text)]


def _status(arguments: Identity, answer: str) -> str:
    return f"{arguments['order_id'].strip()} {json.loads(answer)['status']}"


def _sorted(value: Any) -> Any:
    return sorted(value) if isinstance(value, list) else value


# Everything that says what is wanted is in the identity. A call with other items is not a repeat: it
# goes to the shop, which allows only one and says so itself.
SHOP = {
    # The reason is left out: the order is cancelled once, whatever the second call gives as the reason.
    "cancel_pending_order": Write(("order_id",), _order_is("cancelled"), _status),
    "return_delivered_order_items": Write(
        ("order_id", "item_ids", "payment_method_id"),
        _order_is("return requested", ("return_items", "item_ids"), ("return_payment_method_id", "payment_method_id")),
        _status,
    ),
    "exchange_delivered_order_items": Write(
        ("order_id", "item_ids", "new_item_ids", "payment_method_id"),
        _order_is(
            "exchange requested",
            ("exchange_items", "item_ids"),
            ("exchange_new_items", "new_item_ids"),
            ("exchange_payment_method_id", "payment_method_id"),
        ),
        _status,
    ),
    # The order does not say which items it had before, nor always how the difference was paid.
    "modify_pending_order_items": Write(
        ("order_id", "item_ids", "new_item_ids", "payment_method_id"), _items_are_new, _status
    ),
}

# --- The airline -------------------------------------------------------------------------------


def _reservation_cancelled(read: Read, who: Identity) -> list[FoundEffect]:
    text = read("get_reservation_details", reservation_id=who["reservation_id"])
    cancelled = json.loads(text).get("status") == "cancelled"
    return [found(f"{who['reservation_id']} cancelled", who, text)] if cancelled else []


def _bookings(read: Read, who: Identity) -> list[FoundEffect]:
    """The reservations of this user for the same people on the same flights."""
    out = []
    for reservation_id in json.loads(read("get_user_details", user_id=who["user_id"]))["reservations"]:
        text = read("get_reservation_details", reservation_id=reservation_id)
        has = json.loads(text)
        if _flights(has["flights"]) == _flights(who["flights"]) and _people(has) == _people(who):
            paid = [{"payment_id": p["payment_id"], "amount": p["amount"]} for p in has["payment_history"]]
            out.append(found(reservation_id, {**has, **who, "payment_methods": paid}, text))
    return out


def _flights(flights: Any) -> list[Any]:
    return [(flight["flight_number"], flight["date"]) for flight in flights]


def _people(record: Mapping[str, Any]) -> list[Any]:
    return [(p["first_name"], p["last_name"], p["dob"]) for p in record["passengers"]]


def _certificates(read: Read, who: Identity) -> list[FoundEffect]:
    methods = json.loads(read("get_user_details", user_id=who["user_id"]))["payment_methods"].values()
    return [
        found(
            m["id"],
            {**who, "amount": m["amount"]},
            f"Certificate {m['id']} added to user {who['user_id']} with amount {m['amount']}.",
        )
        for m in methods
        if m["source"] == "certificate"
    ]


AIRLINE = {
    "cancel_reservation": Write(
        ("reservation_id",),
        _reservation_cancelled,
        lambda arguments, answer: f"{arguments['reservation_id'].strip()} cancelled",
    ),
    # The same people on the same flights are the same booking. Another cabin, price or payment in a
    # second try is a conflict, and not a second booking.
    "book_reservation": Write(
        ("user_id", "flights", "passengers"),
        _bookings,
        lambda arguments, answer: json.loads(answer)["reservation_id"],
        content=(
            "origin",
            "destination",
            "flight_type",
            "cabin",
            "payment_methods",
            "total_baggages",
            "nonfree_baggages",
            "insurance",
        ),
        wanted_again=True,
    ),
    "send_certificate": Write(
        ("user_id",),
        _certificates,
        lambda arguments, answer: next((word for word in answer.split() if word.startswith("certificate_")), None),
        content=("amount",),
        wanted_again=True,
    ),
}

WRITES = SHOP | AIRLINE

# --- All other tools ---------------------------------------------------------------------------

SETS_A_VALUE = {
    "modify_pending_order_address",
    "modify_pending_order_payment",
    "modify_user_address",
    "update_reservation_baggages",
    "update_reservation_flights",
    "update_reservation_passengers",
}

READS = {
    "calculate",
    "find_user_id_by_email",
    "find_user_id_by_name_zip",
    "get_order_details",
    "get_product_details",
    "get_reservation_details",
    "get_user_details",
    "list_all_airports",
    "list_all_product_types",
    "search_direct_flight",
    "search_onestop_flight",
    "think",
}

# It hands the user to a person and has only a free text as its argument, so nothing says which calls
# are the same. PlotArmor lets it through and records it as unprotected.
NOT_PROTECTED = {"transfer_to_human_agents"}


def declared(name: str, read: Read) -> dict[str, Any]:
    """The settings of `armor.tool` for one tool."""
    if name in READS:
        return {"side_effect": "read", "timeout_ms": TIMEOUT_MS}
    if name in SETS_A_VALUE:
        return {"side_effect": "write", "idempotency": "natural", "timeout_ms": TIMEOUT_MS, "errors": ERRORS}
    if name in NOT_PROTECTED:
        return {"side_effect": "write", "timeout_ms": TIMEOUT_MS, "errors": ERRORS}
    write = WRITES[name]  # a tool that nobody has looked at is an error, not a guess
    return {
        "side_effect": write.kind,
        "identity_fields": write.identity,
        "content_fields": write.content,
        "effect_id_field": "effect",
        "read_back": lambda identity: write.find(read, identity),
        "timeout_ms": TIMEOUT_MS,
        "errors": ERRORS,
    }
