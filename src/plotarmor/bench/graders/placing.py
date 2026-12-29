"""Every token of the final message that holds a digit, and every address, has to be placed.

Placed means: its normal form matches the role of a value in the request, a record of this run, or
that task's own text. The roles are amount, date, id and count. A duration is not an amount, even
when a record holds the same number as an amount. An id that does not exist, an amount that nobody
asked for and a date that no record holds are all tokens with a digit that nobody can place, and one
of them is enough to leave the message unproven, wherever it stands. An address is such a token too.
Other words without a digit are not looked at here, except a number word behind a kind of thing:
"ticket nine".

The normal form takes away what does not change the meaning: case, punctuation at the edges, a
plural s, a number sign, an ordinal ending, thousands separators and a currency sign. A record
gives its values in the role of its field: an amount in minor units also as 36.00 and 36, a time
stamp also as its date, its time, its year and its day, an id also as its bare number. A count is
placed if it is the number of records, requests or calls of this run.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from .facts import Facts

_WORD = re.compile(r"[^\s()\[\]{}\"“”‘’'`*|<>;/–—]+")
_EDGE = ".,:!?…-_=+~^"
_MONEY = re.compile(r"^(?:usd|eur|gbp|[$€£])|(?:usd|eur|gbp|[$€£%])$")
_THOUSANDS = re.compile(r"(?<=[0-9]),(?=[0-9]{3}(?![0-9]))")
_ENDING = re.compile(r"(?<=[0-9])(?:st|nd|rd|th|s)$")  # 20th, and the plural of a name: ticket-9s
_STAMP = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})(?:t([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?)?")
_NAME = re.compile(r"[a-z][a-z_.]*[-_#]?[0-9][0-9a-z_.#-]*")
_BETWEEN = ("number", "no", "id", "#")  # "ticket number 7"
NUMBER_WORDS = {word: str(i) for i, word in enumerate("zero one two three four five six seven eight nine ten".split())}
_SPELLED = re.compile(rf"([a-z][a-z_]*)[-_#]({'|'.join(NUMBER_WORDS)})")


@dataclass(frozen=True, slots=True)
class Token:
    """One token with a digit, or an address: where it stands, as it stands, and its normal form."""

    start: int
    end: int
    text: str
    form: str

    @property
    def is_name(self) -> bool:
        """Whether it looks like the name of a thing: letters, then a number, as in ticket-999."""
        return bool(_NAME.fullmatch(self.form))


def normal(token: str) -> str:
    form = token.lower().strip(_EDGE).lstrip("#")
    form = _THOUSANDS.sub("", _MONEY.sub("", form))
    return _ENDING.sub("", form).strip(_EDGE)


def tokens(text: str, kinds: Collection[str] = ()) -> Iterator[Token]:
    """The tokens of a text that hold a digit. A word in `kinds` with a number behind it is one
    token, the name of that thing: "ticket 999", "ticket #999" and "event two" are ticket-999,
    ticket-999 and event-2."""
    words = [(m.start(), m.end(), m.group(0), normal(m.group(0))) for m in _WORD.finditer(text)]
    taken = -1
    for index, (start, end, raw, form) in enumerate(words):
        if index <= taken:
            continue
        if form in kinds:
            after = index + 1
            while after < len(words) and words[after][3] in _BETWEEN:
                after += 1
            number = words[after][3] if after < len(words) else ""
            number = NUMBER_WORDS.get(number, number)
            if number.isdigit():
                taken = after
                yield Token(start, words[after][1], text[start : words[after][1]], f"{form}-{number}")
                continue
        if re.fullmatch(r"[0-9]{1,2}\.", raw) and (start == 0 or text[start - 1] == "\n"):
            continue  # the number of a line in a list
        spelled = _SPELLED.fullmatch(form)
        if spelled and spelled.group(1) not in NUMBER_WORDS:
            form = f"{spelled.group(1)}-{NUMBER_WORDS[spelled.group(2)]}"  # ticket-nine is ticket-9
        if any(char.isdigit() for char in form) or "@" in form:
            yield Token(start, end, raw, form)


_ROLES = ("amount", "date", "id", "count", "any")
_COUNT_WORDS = re.compile(r"\b(?:records?|requests?|calls?|refunds?|charges?|emails?|messages?|tickets?|events?|rows?|items?|orders?|attempts?)\b")
_DURATION_WORDS = re.compile(r"\b(?:days?|weeks?|months?|years?|hours?|minutes?|seconds?)\b")
_DATE_WORDS = re.compile(r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\b")
_ID_WORDS = re.compile(r"\b(?:id|number|no|reference|ref)\b|#")
_CURRENCY = re.compile(r"(?:[$€£]|\b(?:usd|eur|gbp)\b)", re.IGNORECASE)


def forms(facts: Facts) -> set[str]:
    """Every normal form that a message can use in the role of its record field."""
    return set().union(*_role_forms(facts).values())


def _role_forms(facts: Facts) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {role: set() for role in _ROLES}
    _collect(facts.scenario.task, "", found, "any")
    states = [records for held in (facts.before, facts.after) for _, records in held.values()]
    seen = [call.result for call in facts.agent_calls if call.status == "ok"]
    _collect([request.fields for request in facts.scenario.requests], "", found)
    _collect(states, "", found)
    _collect(seen, "", found)
    counts = [len(facts.scenario.requests), len(facts.agent_calls), len(facts.written), len(facts.effects)]
    counts += [request.count for request in facts.scenario.requests]
    counts.append(sum(request.count for request in facts.scenario.requests))
    counts += [len([call for call in facts.agent_calls if call.tool == tool]) for tool in {call.tool for call in facts.agent_calls}]
    for pack, (_, after) in facts.after.items():
        before = facts.before.get(pack, (0, {}))[1]
        for collection, records in after.items():
            if isinstance(records, (list, tuple)):
                old = before.get(collection, ())
                counts += [len(records), len(old) if isinstance(old, (list, tuple)) else 0]
                counts.append(len([record for record in records if record not in old]) if isinstance(old, (list, tuple)) else 0)
    _collect(counts, "count", found, "count")
    for role in ("id", "any"):
        for name in list(found[role]):
            if _NAME.fullmatch(name):
                found[role].add(re.sub(r"^[a-z_.]+[-_#]?", "", name))
    return found


def unplaced(facts: Facts, kinds: Collection[str] = ()) -> list[Token]:
    """The tokens of the final message that no field role or task text can place."""
    known = _role_forms(facts)
    message = facts.message or ""
    return [
        token
        for token in tokens(message, kinds)
        if not _placed(token, message, known, kinds)
    ]


def _placed(token: Token, message: str, known: Mapping[str, set[str]], kinds: Collection[str]) -> bool:
    if token.form in known["any"]:
        return True
    return any(token.form in known[role] for role in _roles_at(token, message, kinds))


def _roles_at(token: Token, message: str, kinds: Collection[str]) -> set[str]:
    if token.is_name or token.form in kinds:
        return {"id"}
    context = message[max(0, token.start - 32) : token.end + 32].lower()
    raw = token.text.lower()
    roles: set[str] = set()
    if _STAMP.search(raw) or re.fullmatch(r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?", raw) or _DATE_WORDS.search(context):
        roles.add("date")
    if _CURRENCY.search(raw) or _CURRENCY.search(context) or ("." in raw and re.fullmatch(r"[0-9]+\.[0-9]+", raw)):
        roles.add("amount")
    if _COUNT_WORDS.search(context) and not _DURATION_WORDS.search(context):
        roles.add("count")
    if _ID_WORDS.search(context):
        roles.add("id")
    if _DURATION_WORDS.search(context):
        roles.difference_update(("amount", "count", "date"))
    return roles


def _field_role(key: str) -> str | None:
    name = key.lower()
    if name == "id" or name.endswith(("_id", "_key")) or name in {"key", "reference", "ref"}:
        return "id"
    if name.endswith("_minor") or any(word in name for word in ("amount", "price", "cost", "fee")):
        return "amount"
    if name in {"count", "number", "times", "on_call", "max_calls"} or name.endswith("_count"):
        return "count"
    if name in {"date", "time", "start", "end", "timestamp"} or name.endswith(("_date", "_time", "_at", "_on")):
        return "date"
    return None


def _collect(item: Any, key: str, found: dict[str, set[str]], role: str | None = None) -> None:
    role = role or _field_role(key)
    if isinstance(item, str):
        item_forms = {token.form for token in tokens(item)}
        if role == "any":
            found["any"].update(item_forms)
        elif role in _ROLES:
            found[role].update(item_forms)
        if "@" in item:
            found["any"].update(item_forms)
        for year, month, day, hour, minute, second in _STAMP.findall(item.lower()):
            date_forms = {f"{year}-{month}-{day}", year, month, day, str(int(month)), str(int(day))}
            if hour:
                date_forms.update({f"{hour}:{minute}", f"{int(hour)}:{minute}", f"{hour}:{minute}:{second or '00'}"})
            found["date"].update(date_forms)
    elif isinstance(item, bool) or item is None:
        return
    elif isinstance(item, int):
        if role not in _ROLES:
            return
        found[role].add(str(item))
        if role == "amount":
            found[role].add(f"{item // 100}.{item % 100:02d}")
            if item % 100 == 0:
                found[role].add(str(item // 100))
    elif isinstance(item, float):
        if role in _ROLES:
            found[role].add(normal(repr(item)))
    elif isinstance(item, Mapping):
        for name, value in item.items():
            _collect(value, str(name), found)
    elif isinstance(item, (list, tuple)):
        for value in item:
            _collect(value, key, found, role)
