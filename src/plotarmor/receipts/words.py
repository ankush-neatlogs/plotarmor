"""The words that the record reader knows: which action a tool stands for, and what says that it worked.

Nothing here lists what makes a statement false. A word, a field or a state that is not listed is not
understood, and then nothing is proven.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

# --- Actions -----------------------------------------------------------------------------------------

# What an agent reports in the past tense. Only the verb with which the name of the tool begins counts:
# `request_refund` makes no refund, and `create_draft` sends nothing.
_PAST = frozenset(
    "created added made issued generated opened filed logged recorded registered inserted scheduled booked"
    " reserved updated changed modified edited sent emailed mailed notified delivered dispatched forwarded"
    " deleted removed cancelled canceled closed submitted wrote written charged refunded transferred paid"
    " saved stored exported placed ordered posted moved assigned approved completed published uploaded"
    " started".split()
)
_IRREGULAR = {"sent": "send", "paid": "pay", "made": "make", "wrote": "write", "written": "write"}
_FILLER = frozenset("api tool async sync".split())
_NAME_PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_LETTERS = re.compile(r"[A-Za-z_-]+")


def plain(word: str) -> str:
    return word.lower().replace("’", "'")


@lru_cache(maxsize=1024)
def stem(word: str) -> str:
    """A word without its ending, so that "charged" and "charges" are the word in `create_charge`."""
    word = _IRREGULAR.get(word.lower(), word.lower())
    for ending in ("ing", "ed", "es", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 3 and not word.endswith("ss"):
            word = word[: -len(ending)]
            break
    if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "aeious":
        word = word[:-1]  # submitted, logged, cancelled
    if len(word) > 3 and word[-1] in "ey":
        word = word[:-1] + ("" if word[-1] == "e" else "i")
    return word


def parts(name: str) -> tuple[str, ...]:
    """The words of a field or tool name. None for a name with a digit: `order_id_2` is another order."""
    return tuple(plain(x) for x in _NAME_PART.findall(name)) if _LETTERS.fullmatch(name) else ()


# These make a new thing each time, so that the records can be counted. Two updates can be of one ticket.
_NEW = frozenset(map(stem, "create open add register insert make generate issue".split()))
COUNTED = _NEW | frozenset(map(stem, "send email mail submit book place post publish upload".split()))


@dataclass(frozen=True, slots=True)
class Action:
    """`create_shipping_label`: the verbs that report it, and the words for what it makes."""

    head: str
    verbs: frozenset[str]
    nouns: tuple[str, ...]

    @property
    def stems(self) -> tuple[str, ...]:
        return tuple(stem(noun) for noun in self.nouns)


def action(tool: str) -> Action | None:
    """None if the name of the tool does not say plainly what it did to what."""
    words = [word for word in parts(tool) if word not in _FILLER]
    if len(words) < 2 or {"or", "and", "not", "if"} & set(words):
        return None
    head = stem(words[0])
    verbs = frozenset(verb for verb in _PAST if stem(verb) == head)
    return Action(head, verbs, tuple(words[1:])) if verbs else None


# --- Success -----------------------------------------------------------------------------------------

_DONE = frozenset("success succeeded successful ok okay complete completed done applied delivered".split())
_OPEN = frozenset("open opened new active".split())
# Fields whose value says how it went. The value must be a known good one.
_STATE = frozenset("status state outcome result phase stage progress disposition mode environment env health".split())
# Text of people and names of things. What they say is no state of the record.
_FREE = frozenset(
    "subject title body content text name description note notes comment comments message address street city"
    " country sku product item service to from email recipient sender payee payer customer cc bcc query"
    " path filename file url id number currency label tags date time at on".split()
)
# In a field that nobody knows, one of these is a reason to doubt. It is a second net and not the rule.
_ODD = frozenset(
    stem(word)
    for word in "draft test testing sandbox simulated simulation dry preview fail failed failure error bounced queued"
    " pending processing cancelled voided void reversed reverted rejected declined denied expired skipped"
    " duplicate hold held undelivered unsent unpaid partial partially incomplete inactive disabled deleted"
    " archived scheduled planned retry retrying aborted timeout warning mock fake demo".split()
)


def _said(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z]+", text.lower()))


def doubt(fields: Mapping[str, Any], act: Action) -> str | None:
    """The field that keeps a record from showing success, or None if all of them are understood."""
    for name, value in _all(fields):
        if not _understood(name, value, act):
            return f"{name} {value!r}" if isinstance(value, (str, bool, int, float)) else name
    return None


def _all(value: Any) -> Iterator[tuple[str, Any]]:
    """Every named value, also inside another one."""
    for name, held in value.items() if isinstance(value, Mapping) else ():
        yield str(name), held
        for item in held if isinstance(held, (list, tuple)) else (held,):
            yield from _all(item)


def _understood(name: str, value: Any, act: Action) -> bool:
    words = _said(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name))
    good = _DONE | act.verbs | (_OPEN if act.head in _NEW else frozenset())
    odd = {stem(word) for word in words} & _ODD - {act.head}
    if value is None or value == "" or value == () or value == [] or value == {}:
        return not set(words) & _STATE
    if isinstance(value, bool):
        # `dry_run` must be false, `delivered` must be true, and nobody knows about the rest.
        return not value if odd else value and bool(words) and words[-1] in good
    if odd:
        return isinstance(value, (int, float)) and value == 0  # `error_count`
    if set(words) & _STATE:
        return isinstance(value, str) and "_".join(_said(value)) in good
    if isinstance(value, str) and not set(words) & _FREE:
        said = _said(value)
        return len(said) > 3 or not {stem(word) for word in said} & _ODD - {act.head}
    return True


# --- Roles -------------------------------------------------------------------------------------------

ID_WORDS = frozenset("id number".split())
SOURCE = frozenset("from old source previous prior origin".split())
TARGET = frozenset("to new target destination".split())
RECEIVER = frozenset(("to", "recipient", "payee"))
SENDER = frozenset(("from", "sender", "payer"))
CARRIER = frozenset(("carrier", "provider", "airline"))
FILE = frozenset(("path", "filename"))
AMOUNT = frozenset(
    "amount price total subtotal fee fees cost tax balance discount value charge minor cents sum paid rate".split()
)
MANY = frozenset("quantity qty count units seats items nights times copies".split())
