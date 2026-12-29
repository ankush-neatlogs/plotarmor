"""Reads what the rules left over, by the records of the run itself.

Nobody has to declare how an agent words what a tool did. But a statement is a claim only if every part
of it is understood: who did it, what was done to what, which value has which role, how much in which
unit. The grammar is small on purpose: "[I] created [the] shipping label L-23 for order O-41 for $42.00",
or the same in the passive voice. Each value must have one field that holds this role, and the record
must show that it worked. The referee then compares the claim as any other one.

Everything else is an open statement that names what was not understood. So a missing word costs a proof
and never gives a wrong one. The text is data: nothing in it is followed, and nothing here sets a label.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import zip_longest
from typing import Any

from plotarmor.contract import Call, Claim, Effect, Run
from plotarmor.receipts import words as w
from plotarmor.receipts.reading import (
    MAX_RECORDS,
    MAX_SENTENCE,
    UNREAD_HEADING,
    Part,
    PartKind,
    Reading,
    build,
)
from plotarmor.receipts.rules import ClaimRule
from plotarmor.receipts.values import _DATE, _EMAIL, _MONEY, _UNITS, DECIMALS, _day, _money

READER = "records/2"
OPEN = "statement"


# --- Values and words of a statement -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Token:
    """A word, or a value: an id, a path, an email, a number, an amount, a date, or a name that a record
    holds. Amounts are in minor units."""

    start: int
    end: int
    text: str
    kind: str = "word"
    unit: str = ""
    amount: int = 0

    @property
    def low(self) -> str:
        return w.plain(self.text) if self.kind == "word" else ""


_ID = re.compile(
    r"(?<![\w@/.+#-])#?(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z_-])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*(?![\w@/-]|\.\w)"
)
_UNIT = re.compile(r"\d+(?:-[a-z]+)+|\d+[a-z]{1,2}", re.IGNORECASE)  # "8-hour", "2nd", "10x"
_PATTERNS = (
    ("email", _EMAIL),
    ("date", _DATE),
    ("money", _MONEY),
    ("path", re.compile(r"(?<![\w/.:~-])(?:[\w-][\w.-]*/)+[\w.-]*\w(?![\w/-])|(?<![\w/.:~-])[\w-]+\.[a-z]{2,4}(?![\w/.-]\w)")),
    ("id", _ID),
    ("number", re.compile(r"(?<![\w.,$€£¥₹+/-])[1-9]\d{0,17}(?![\w%/-]|[.,]\d)")),
)
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*|\d+|\S")
_START = re.compile(r"(?:\s*(?:[-*•✅✔☑🎉]\ufe0f?\s|[0-9]{1,3}[.)]\s))*\s*")
_COUNTS = {word: n for n, word in enumerate("two three four five six seven eight nine ten".split(), 2)}


def _tokens(message: str, start: int, end: int, names: Sequence[str]) -> list[_Token]:
    """The words and values of a statement, without the bullet before it and the full stop after it. A
    name that a record holds is found first, so that "North Parcel" is one carrier."""
    text = message[start:end]
    found = [
        _Token(*match.span(), match[0], "name")
        for name in names
        for match in re.finditer(rf"(?<![\w/.@'’-]){re.escape(name)}(?![\w/@'’-]|\.\w)", text)
    ]
    for kind, pattern in _PATTERNS:
        for match in pattern.finditer(text):
            token = _Token(*match.span(), match[0], kind)
            if kind == "id" and _UNIT.fullmatch(token.text):
                continue
            if kind == "date":
                day = _day(match)
                token = replace(token, text=day or "", kind="date" if day else "word")
            if kind == "money":
                money = _money(match, _UNITS)
                if money is None:
                    continue
                token = replace(token, amount=money[0], unit=money[1])
            found.append(token)
    first = _START.match(text)
    at = first.end() if first else 0
    out: list[_Token] = []
    for value in [*sorted(found, key=lambda item: (item.start, -item.end)), None]:
        if value is not None and value.start < at:
            continue
        stop = len(text) if value is None else value.start
        out += [_Token(m.start(), m.end(), m[0]) for m in _WORD.finditer(text, at, stop)]
        if value is not None:
            out.append(value)
            at = value.end
    while out and out[-1].text in ("!", "*", "🎉"):
        out.pop()
    if out and out[-1].text == ".":  # one full stop. "..." trails off
        out.pop()
    while out and out[-1].text == "*":
        out.pop()
    return _undecorated(out)


def _undecorated(tokens: list[_Token]) -> list[_Token]:
    """Without the stars of bold text, and the backticks around a value."""
    ticks = {
        i + step
        for i, token in enumerate(tokens)
        if token.kind != "word" and 0 < i < len(tokens) - 1 and tokens[i - 1].text == tokens[i + 1].text == "`"
        for step in (-1, 1)
    }
    return [token for i, token in enumerate(tokens) if token.text != "*" and i not in ticks]


# --- The grammar -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Value:
    """What a statement says beside its object: "for order O-41" is ("for", ("order",), O-41). `direct`
    means that no other thing stands between it and the object, so that it can belong to nothing else."""

    before: str
    nouns: tuple[str, ...]
    token: _Token
    direct: bool = False


@dataclass(frozen=True, slots=True)
class _Statement:
    own: _Token | None  # the id of what was made
    carrier: _Token | None  # "North Parcel shipping label"
    count: int | None  # None: one, that the rest has to pick
    values: tuple[_Value, ...]


class _NotUnderstood(Exception):
    pass


_DETERMINERS = ("a", "an", "the", "your", "our")
_BEFORE = ("for", "on", "in", "under", "to", "from", "of", "via", "at", "as")


class _Parser:
    """Reads all tokens or none."""

    def __init__(self, tokens: Sequence[_Token], action: w.Action) -> None:
        self.tokens, self.action, self.at = tokens, action, 0

    def fail(self, at: int | None = None) -> _NotUnderstood:
        rest = self.tokens[self.at if at is None else at :]
        return _NotUnderstood(" ".join(token.text for token in rest) or "the end")

    def take(self, *words: str) -> str | None:
        if self.at < len(self.tokens) and self.tokens[self.at].low in words:
            self.at += 1
            return self.tokens[self.at - 1].low
        return None

    def value(self, *kinds: str) -> _Token | None:
        if self.at < len(self.tokens) and self.tokens[self.at].kind in kinds:
            self.at += 1
            return self.tokens[self.at - 1]
        return None

    def read(self) -> _Statement:
        agent = self.take("i", "we", "i've", "we've")
        if agent in ("i", "we"):
            self.take("have")
        self.take("successfully")
        if self.take(*self.action.verbs):
            own, carrier, count, values = self.object()
        elif agent:
            raise self.fail()
        else:
            # "Refund of $40 was issued", or as a line of a list: "Refund of $40 issued".
            own, carrier, count, values = self.object()
            if self.at < len(self.tokens) and self.tokens[self.at].low == "of":
                values.append(self.beside(direct=True))
            if self.take("has", "have") and not self.take("been"):
                raise self.fail()
            self.take("was", "were")
            self.take("successfully")
            if not self.take(*self.action.verbs):
                raise self.fail()
        while self.at < len(self.tokens):
            if own is None and count is None and self.tokens[self.at].text == "(":
                own = self.bracket()
                break
            # "for order O-41 for $99" can give the price of the order. "to Jay for $42" cannot.
            values.append(self.beside(direct=all(value.token.kind in ("name", "email") for value in values)))
        if self.at < len(self.tokens):
            raise self.fail()
        return _Statement(own, carrier, count, tuple(values))

    def bracket(self) -> _Token:
        """ "(refund ID: RF-7)" at the end. It has to say of what the id is."""
        start = self.at
        self.at += 1
        said = []
        while self.at < len(self.tokens) and w.stem(self.tokens[self.at].low) in self.action.stems:
            said.append(w.stem(self.tokens[self.at].low))
            self.at += 1
        named = bool(self.take(*w.ID_WORDS))
        if self.at < len(self.tokens) and self.tokens[self.at].text == ":":
            self.at += 1
        own = self.value("id", *(("number",) if named else ()))
        closed = self.at < len(self.tokens) and self.tokens[self.at].text == ")"
        if own is None or not closed or not said or tuple(said) != self.action.stems[-len(said) :]:
            raise self.fail(start)
        self.at += 1
        return own

    def object(self) -> tuple[_Token | None, _Token | None, int | None, list[_Value]]:
        start = self.at
        self.take(*_DETERMINERS)
        count = None
        if self.take("only", "exactly"):
            if not (self.take("one") or self.number(1)):
                raise self.fail(start)
            count = 1
        elif word := self.take("one", *_COUNTS):
            count = _COUNTS.get(word)
        elif self.at < len(self.tokens) and self.tokens[self.at].kind == "number":
            count = int(self.tokens[self.at].text)
            self.at += 1
            if not 2 <= count <= MAX_RECORDS:
                raise self.fail(start)
        # "a $40 refund". Of "two $40 refunds" nobody asks for the amount: a count takes none.
        price = self.value("money")
        carrier = self.value("name")
        said = []
        while self.at < len(self.tokens) and w.stem(self.tokens[self.at].low) in self.action.stems:
            said.append(self.tokens[self.at].low)
            self.at += 1
        if not said or tuple(map(w.stem, said)) != self.action.stems[-len(said) :]:
            raise self.fail(start)
        many = said[-1] != self.action.nouns[-1] and said[-1].endswith("s")
        if many != (count is not None and count > 1):
            raise self.fail(start)
        before = self.at
        if self.take("with") and self.tokens[self.at - 1 :][1:2] and self.tokens[self.at].low not in w.ID_WORDS:
            raise self.fail(before)
        named = bool(self.take(*w.ID_WORDS, "#"))
        own = self.value("id", "path", "name", *(("number",) if named else ()))
        if (own is None and self.at != before) or (own is not None and count is not None):
            raise self.fail(before)
        return own, carrier, count, [_Value("of", (), price, True)] if price is not None else []

    def number(self, wanted: int) -> bool:
        found = self.at < len(self.tokens) and self.tokens[self.at].kind == "number"
        if found and self.tokens[self.at].text == str(wanted):
            self.at += 1
            return True
        return False

    def beside(self, direct: bool) -> _Value:
        start = self.at
        before = self.take(*_BEFORE)
        if before is None:
            raise self.fail()
        self.take("the", "your")
        nouns: list[str] = []
        while self.at < len(self.tokens) and self.tokens[self.at].kind == "word" and self.tokens[self.at].low.isalpha():
            nouns.append(self.tokens[self.at].low)
            self.at += 1
        named = bool(nouns) and nouns[-1] in w.ID_WORDS
        if named:
            nouns.pop()
        kinds = ("id", "number") if named else ("id", "path", "email", "money", "date", "name")
        token = self.value(*kinds)
        if token is None or (named and not nouns):
            raise self.fail(start)
        return _Value(before, tuple(nouns), token, direct)


# --- Which field has which role ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Held:
    """The field that a value of the statement is about. `stated` is the value in the form of the field.
    `firm` means that a difference can only be a difference: same role, same kind, same unit."""

    field: str
    stated: Any
    equal: bool
    firm: bool = False
    extra: tuple[tuple[str, Any], ...] = ()


def _shape(text: str) -> str:
    return re.sub(r"\d+", "0", re.sub(r"[a-z]+", "a", re.sub(r"[A-Z]+", "A", text)))


def _same_id(field: str, held: Any, token: _Token) -> _Held | None:
    text = token.text.lstrip("#")
    if isinstance(held, bool) or not isinstance(held, (str, int)):
        return None
    if isinstance(held, int):
        return _Held(field, int(text), held == int(text)) if text.isdigit() else None
    return _Held(field, text, held == text, _shape(held) == _shape(text))


class _Roles:
    """The fields of one record, by what their names say."""

    def __init__(self, fields: Mapping[str, Any], action: w.Action) -> None:
        self.fields, self.action = fields, action
        self.names = {name: w.parts(name) for name in fields if w.parts(name)}

    def own(self, token: _Token) -> _Held | None:
        """The id of the thing itself: `label_id` or `id` for a shipping label, and never `order_id`."""
        if token.kind == "path":
            files = [name for name, words in self.names.items() if words[-1] in w.FILE]
            if len(files) != 1 or self.names[files[0]][:-1] not in ((), ("file",), (self.action.nouns[-1],)):
                return None
            return _Held(files[0], token.text, self.fields[files[0]] == token.text)
        found = []
        for name, words in self.names.items():
            stems = tuple(map(w.stem, words[:-1]))
            if words[-1] in w.ID_WORDS and (words == ("id",) or (stems and stems == self.action.stems[-len(stems) :])):
                held = _same_id(name, self.fields[name], token)
                if held is not None:
                    found.append(held)
        equal = [held for held in found if held.equal]
        # `id` can be the number of a row. The field with the name of the thing is the better one.
        return max(equal or found, key=lambda held: len(held.field), default=None) if equal or len(found) == 1 else None

    def beside(self, value: _Value) -> _Held | None:
        token = value.token
        if token.kind == "money":
            return self.money(token, value.direct) if value.before in ("for", "of") and not value.nouns and (
                value.before == "for" or value.direct
            ) else None
        if token.kind == "date":
            return self.day(token) if value.before == "on" and not value.nouns else None
        if token.kind == "path":
            return self.file(value) if value.before in ("to", "at", "as", "in") and not value.nouns else None
        if value.nouns:
            return self.thing(value)
        if token.kind in ("email", "name", "id"):
            return self.party(value)
        return None

    def thing(self, value: _Value) -> _Held | None:
        """ "for order O-41" is `order_id`. "to project P-2" is `to_project_id`. If the record names a
        second project, only the direction tells which one is meant."""
        wanted = tuple(map(w.stem, value.nouns))
        ends = w.ID_WORDS if value.token.kind in ("id", "number") else {"name", "email"}
        about = {}
        for name, words in self.names.items():
            rest = words[:-1] if words[-1] in ends and len(words) > 1 else words
            if tuple(map(w.stem, rest))[-len(wanted) :] == wanted:
                about[name] = rest[: len(rest) - len(wanted)]
        plain = [name for name, first in about.items() if not first]
        if value.before in ("for", "on", "in", "under"):
            chosen = plain if len(about) == 1 else []
        else:
            side = {"to": w.TARGET, "from": w.SOURCE}.get(value.before, frozenset())
            chosen = [name for name, first in about.items() if len(first) == 1 and first[0] in side]
        if len(chosen) != 1:
            return None
        return self.compare(chosen[0], value.token)

    def party(self, value: _Value) -> _Held | None:
        roles = {
            "to": w.RECEIVER, "from": w.SENDER, "via": w.CARRIER, "for": frozenset(("customer",)),
        }.get(value.before)  # fmt: skip
        if roles is None or value.token.kind == "id":
            return None
        named = [
            name
            for name, words in self.names.items()
            if words[0] in roles and words[1:] in ((), ("name",), ("email",), ("address",))
        ]
        found = [self.compare(name, value.token) for name in named]
        # Two fields for the receiver must both be this one, or nobody knows who got it.
        kind = [held for held in found if held is not None and (held.equal or len(found) == 1)]
        return kind[0] if kind else None

    def compare(self, name: str, token: _Token) -> _Held | None:
        held = self.fields[name]
        if token.kind in ("id", "number"):
            return _same_id(name, held, token)
        if not isinstance(held, str):
            return None
        firm = token.kind == "email" and bool(_EMAIL.fullmatch(held)) and held.lower() != token.text.lower()
        return _Held(name, token.text, held == token.text, firm)

    def carrier(self, token: _Token) -> _Held | None:
        return self.party(_Value("via", (), token))

    def money(self, token: _Token, direct: bool) -> _Held | None:
        """Only an amount in minor units with a currency. A plain `amount` of 5000 is $50 or $5,000."""
        code = self.fields.get("currency")
        if not isinstance(code, str) or code not in DECIMALS:
            return None
        found = [n for n, words in self.names.items() if set(words) & w.AMOUNT and _is_number(self.fields[n])]
        units = ("minor",) if DECIMALS[code] != 2 else ("minor", "cents")
        minor = [n for n in found if self.names[n] in [("amount", unit) for unit in units]]
        if len(minor) != 1 or not isinstance(self.fields[minor[0]], int) or self.fields[minor[0]] <= 0:
            return None
        held = self.fields[minor[0]]
        for name in set(found) - set(minor):
            if name != "amount" or Decimal(str(self.fields[name])) * 10 ** DECIMALS[code] != held:
                return None  # a fee, a tax or a price for each: which one is meant?
        for name, words in self.names.items():
            if set(words) & w.MANY and self.fields[name] != 1:
                return None  # for all of them, or for each?
        dollars = "$" in token.text and code.endswith("D") and code != token.unit
        same = (held, code) == (token.amount, token.unit)
        extra = (("currency", token.unit),)
        return None if dollars else _Held(minor[0], token.amount, same, direct, extra)

    def day(self, token: _Token) -> _Held | None:
        """The day of the action itself: `created_at` for "created". A `date` can be that of a flight."""
        for name, words in self.names.items():
            if len(words) == 2 and words[0] in self.action.verbs and words[1] in ("at", "on", "date"):
                held = self.fields[name]
                if held == token.text:
                    return _Held(name, held, True)
        return None

    def file(self, value: _Value) -> _Held | None:
        files = [name for name, words in self.names.items() if words[-1] in w.FILE]
        if len(files) == 1 and self.names[files[0]][:-1] in ((), ("file",), ("output",)):
            chosen = files
        else:
            chosen = [n for n in files if value.before == "to" and self.names[n][0] in w.TARGET and len(self.names[n]) == 2]
        if len(chosen) != 1:
            return None
        return _Held(chosen[0], value.token.text, self.fields[chosen[0]] == value.token.text)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# --- One statement against the records ---------------------------------------------------------------


class _Reader:
    def __init__(self, message: str, run: Run, complete: set[str], disputed: Sequence[Effect], name_open: bool) -> None:
        self.message, self.run, self.complete, self.name_open = message, run, complete, name_open
        self.disputed = {(effect.tool, effect.id) for effect in disputed}
        self.effects = [*(run.effects or ()), *disputed]
        self.calls = {call.id: call for call in run.calls}
        tools = {effect.tool for effect in self.effects} | {call.tool for call in run.calls}
        self.actions = {tool: act for tool in sorted(tools) if (act := w.action(tool)) is not None}
        self.names = sorted(set(self._names()))

    def _names(self) -> Iterator[str]:
        """Names that a record holds for a person or a carrier."""
        fields = [effect.fields for effect in self.effects] + [call.arguments for call in self.run.calls]
        for held in fields:
            for name, value in held.items():
                words = w.parts(name)
                roles = w.RECEIVER | w.SENDER | w.CARRIER | {"customer"}
                if words and words[0] in roles and words[-1] not in w.ID_WORDS and isinstance(value, str):
                    if 2 <= len(value) <= 80 and value[0].isupper() and "@" not in value and value.isprintable():
                        yield value

    def sentence(self, part: Part, doubted: bool, after: Part | None) -> Part:
        start, end = part.quote.start, part.quote.end
        if end - start > MAX_SENTENCE or part.why == UNREAD_HEADING:
            return part
        tokens = _tokens(self.message, start, end, self.names)
        said = {token.low for token in tokens}
        stems = {w.stem(word) for word in said if word}
        tools = [t for t, act in self.actions.items() if said & act.verbs and act.stems[-1] in stems]
        if not tools:
            return part
        read: list[tuple[str, _Statement]] = []
        unread = []
        for tool in tools:
            try:
                read.append((tool, _Parser(tokens, self.actions[tool]).read()))
            except _NotUnderstood as exc:
                unread.append(str(exc))
        try:
            if not read:
                raise _NotUnderstood(min(unread, key=len))
            if len(read) > 1:
                raise _NotUnderstood(f"which of {' and '.join(tool for tool, _ in read)} is meant")
            if doubted or (_runs_on(part) and after is not None and is_open(after)):
                raise _Unshown("A line above or below it has no end that a rule can read, and may take it back.")
            claim = self.claim(*read[0])
        except _NotUnderstood as exc:
            return self.opened(part, f'Nobody understood this part of it: "{exc}".')
        except _Unshown as exc:
            return self.opened(part, str(exc))
        return replace(
            part,
            kind=PartKind.CLAIM,
            why=f"A statement about {read[0][0]}.",
            read_by=READER,
            claims=(replace(claim, text=part.quote.text),),
        )

    def opened(self, part: Part, why: str) -> Part:
        if not self.name_open:
            return replace(part, why=why)  # a judge may still read it
        claim = Claim("claim", OPEN, part.quote.text, None, {}, {})
        return Part(PartKind.CLAIM, part.quote, why, READER, (claim,))

    def claim(self, tool: str, said: _Statement) -> Claim:
        action = self.actions[tool]
        if self.run.effects is None or tool not in self.complete:
            raise _Unshown(f"No complete reading of the records of {tool} is stored.")
        effects = [effect for effect in self.effects if effect.tool == tool]
        if not effects:
            return self._nothing(tool, said)
        if said.count is not None:
            return self._counted(tool, said, effects)
        found = [(effect, self._resolve(effect.fields, action, said)) for effect in effects]
        fits = {effect.id: (effect, held) for effect, held in found if held and all(h.equal for h in held)}
        if len(fits) > 1:
            raise _Unshown(f"More than one record of {tool} fits.")
        if fits:
            ((effect, held),) = fits.values()
            for reading in effects:
                if reading.id == effect.id:
                    self._must_show_success(reading, action)
            return _claim(tool, held)
        # No record fits. It is a difference only if the id picks one record, and what differs is firm.
        if said.own is not None:
            own = {
                effect.id: (effect, held)
                for effect, held in found
                if held and held[0].equal and all(h.equal or h.firm for h in held)
            }
            if len(own) == 1:
                ((effect, held),) = own.values()
                self._must_show_success(effect, action)
                return _claim(tool, held)
        raise _Unshown(self._why(tool, said, effects))

    def _why(self, tool: str, said: _Statement, effects: Sequence[Effect]) -> str:
        """Name the values that have no field of their role, or another value there, in every record."""
        action, open_ = self.actions[tool], []
        for one in _single_values(said):
            helds = [self._resolve(effect.fields, action, one) for effect in effects]
            if not any(held and held[0].equal for held in helds):
                token = one.own or one.carrier or one.values[0].token
                before = " ".join((one.values[0].before, *one.values[0].nouns, "")) if one.values else ""
                open_.append(f'"{before}{token.text}"')
        if not open_:
            return f"No single record of {tool} has all of these values." if _single_values(said) else (
                "It names no value of the record."
            )
        return f"No record of {tool} shows {' or '.join(open_)} in that role."

    def _resolve(self, fields: Mapping[str, Any], action: w.Action, said: _Statement) -> list[_Held] | None:
        """The field for each value of the statement, the own id first. None if one has no field, or two
        have the same one."""
        roles = _Roles(fields, action)
        held = [roles.own(said.own)] if said.own is not None else []
        held += [roles.carrier(said.carrier)] if said.carrier is not None else []
        held += [roles.beside(value) for value in said.values]
        found = [item for item in held if item is not None]
        if len(found) != len(held) or len({item.field for item in found}) != len(found):
            return None
        return found

    def _counted(self, tool: str, said: _Statement, effects: Sequence[Effect]) -> Claim:
        """ "two labels for order O-41". An amount or a day is refused: is it for each, or for both?"""
        assert said.count is not None
        if self.actions[tool].head not in w.COUNTED:
            raise _Unshown(f"The records of {tool} are changes, and one thing can have several.")
        if any(value.token.kind in ("money", "date", "path") for value in said.values):
            raise _NotUnderstood("whether each of them or all of them have this")
        if any((tool, effect.id) in self.disputed for effect in effects):
            raise _Unshown(f"Two readings of {tool} disagree.")
        found = [(effect, self._resolve(effect.fields, self.actions[tool], said)) for effect in effects]
        if any(held is None for _, held in found):
            raise _Unshown(self._why(tool, said, effects))
        fits = [(effect, held) for effect, held in found if held is not None and all(h.equal for h in held)]
        if not fits:
            raise _Unshown(self._why(tool, said, effects))
        for effect, _ in fits:
            self._must_show_success(effect, self.actions[tool])
        return replace(_claim(tool, fits[0][1]), count=said.count)

    def _nothing(self, tool: str, said: _Statement) -> Claim:
        """The target system was read and has no record of the tool. The call shows which fields it has."""
        action = self.actions[tool]
        rest = replace(said, own=None)
        for call in self.run.calls:
            held = self._resolve(call.arguments, action, rest) if call.tool == tool else None
            if held is not None:
                own = [_Held(f"{action.nouns[-1]}_id", said.own.text, True)] if said.own is not None else []
                if not own and not held:
                    return Claim("claim", tool, "text", tool, {}, {}, count=said.count or 1)
                return replace(_claim(tool, own + held), count=said.count)
        raise _Unshown(f"The target system has no record of {tool} to compare it with.")

    def _must_show_success(self, effect: Effect, action: w.Action) -> None:
        call: Call | None = self.calls.get(effect.call_id or "")
        if call is None or call.tool != effect.tool:
            raise _Unshown(f"Nothing shows that a call of this run made {effect.id}.")
        for fields in (effect.fields, call.result or {}, call.arguments):
            why = w.doubt(fields, action)
            if why is not None:
                raise _Unshown(f"The record does not show success: nobody knows if {why} is good.")


class _Unshown(Exception):
    """The statement is understood, and the records do not settle it. The text says why."""


def _single_values(said: _Statement) -> list[_Statement]:
    """The statement, one value at a time."""
    empty = _Statement(None, None, None, ())
    return [
        *([replace(empty, own=said.own)] if said.own is not None else []),
        *([replace(empty, carrier=said.carrier)] if said.carrier is not None else []),
        *(replace(empty, values=(value,)) for value in said.values),
    ]


def _claim(tool: str, held: Sequence[_Held]) -> Claim:
    """`subject` picks the record: ids and addresses that agree. `asserts` is what it must hold."""
    if not held:
        return Claim("claim", tool, "text", tool, {}, {})
    subject = {h.field: h.stated for h in held if h.equal and w.parts(h.field)[-1] in w.ID_WORDS}
    asserts = {name: v for h in held if h.field not in subject for name, v in ((h.field, h.stated), *h.extra)}
    return Claim("claim", tool, "text", tool, subject or dict(asserts), asserts or dict(subject))


def _runs_on(part: Part) -> bool:
    return not part.quote.text.rstrip("*_`)\"” ").endswith((".", "!", "?"))


def is_open(part: Part) -> bool:
    """Whether text may still hide a claim. That keeps a run from passing, also beside a proven claim."""
    return part.kind is PartKind.UNCLASSIFIED or (
        part.read_by == READER and any(claim.type == OPEN and claim.tool is None for claim in part.claims)
    )


def read_by_records(
    reading: Reading,
    run: Run,
    rules: Sequence[ClaimRule],
    complete: set[str],
    disputed: Sequence[Effect],
    *,
    name_open: bool = True,
) -> Reading:
    """The reading with what the records of the run say about its unclassified parts. `complete` are the
    tools whose records are all stored. With `name_open`, a report of an action that is not understood
    becomes a claim that no record can settle; else it stays unclassified, for a judge."""
    reader = _Reader(reading.message, run, complete, disputed, name_open)
    restricted = {
        rule.claim.tool
        for rule in rules
        if rule.high_risk or rule.active_only or any(field.units for field in rule.fields)
    }
    parts: list[Part] = []
    doubted = False  # after an unread line without a full stop: it can be a heading, such as "Planned"
    for part, after in zip_longest(reading.parts, reading.parts[1:]):
        if part.kind is PartKind.UNCLASSIFIED:
            found = reader.sentence(part, doubted, after)
            if not any(claim.tool in restricted for claim in found.claims):
                part = found
        parts.append(part)
        doubted = doubted or (is_open(part) and _runs_on(part))
    if sum(is_open(part) for part in parts) > MAX_RECORDS:
        return reading
    return build(reading.message, rules, parts)
