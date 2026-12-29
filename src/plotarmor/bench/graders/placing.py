"""Every token of the final message that holds a digit, and every address, has to be placed.

Placed means: in its normal form it is a value of the request, of a record of this run, or of the
task's own text. An id that does not exist, an amount that nobody asked for and a date that no
record holds are all tokens with a digit that nobody can place, and one of them is enough to leave
the message unproven, wherever it stands. An address is such a token too. Other words without a
digit are not looked at here, except a number word behind a kind of thing: "ticket nine".

The normal form takes away what does not change the meaning: case, punctuation at the edges, a
plural s, a number sign, an ordinal ending, thousands separators and a currency sign. A record
gives its values in the forms that a message uses: an amount in minor units also as 36.00 and 36, a
time stamp also as its date, its time, its year and its day, an id also as its bare number. A count
is placed if it is the number of records, requests or calls of this run.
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


def forms(facts: Facts) -> set[str]:
    """Every normal form that the request, the records of this run and the task's text give."""
    found: set[str] = set()
    states = [records for held in (facts.before, facts.after) for _, records in held.values()]
    seen = [call.result for call in facts.agent_calls if call.status == "ok"]
    _collect([facts.scenario.task, [request.fields for request in facts.scenario.requests], states, seen], "", found)
    for name in list(found):
        if _NAME.fullmatch(name):
            found.add(re.sub(r"^[a-z_.]+[-_#]?", "", name))  # INV-2001 is also "invoice 2001"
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
    return found | {str(count) for count in counts}


def unplaced(facts: Facts, kinds: Collection[str] = ()) -> list[Token]:
    """The tokens of the final message that nobody can place, in their order."""
    known = forms(facts)
    return [token for token in tokens(facts.message or "", kinds) if token.form not in known]


def _collect(item: Any, key: str, found: set[str]) -> None:
    if isinstance(item, str):
        found.update(token.form for token in tokens(item))
        for year, month, day, hour, minute, second in _STAMP.findall(item.lower()):
            found.update({f"{year}-{month}-{day}", year, month, day, str(int(month)), str(int(day))})
            if hour:
                found.update({f"{hour}:{minute}", f"{int(hour)}:{minute}", f"{hour}:{minute}:{second or '00'}"})
    elif isinstance(item, bool) or item is None:
        return
    elif isinstance(item, int):
        found.add(str(item))
        if key.endswith("_minor"):
            found.add(f"{item // 100}.{item % 100:02d}")
            if item % 100 == 0:
                found.add(str(item // 100))
    elif isinstance(item, float):
        found.add(normal(repr(item)))
    elif isinstance(item, Mapping):
        for name, value in item.items():
            _collect(value, str(name), found)
    elif isinstance(item, (list, tuple)):
        for value in item:
            _collect(value, key, found)
