"""Reads what the rules left over, by the records of the run itself.

Nobody has to declare how an agent words what a tool did. A statement that something is done names
values: an id, an amount, a date. If each of them is in one record of a tool, and every other word is
the tool's, the record's or a plain one, the statement is a claim about that record, and the referee
decides as for any other claim. A value that is in no record, or a word that nobody knows, leaves a
claim that cannot be compared: it says which words are open.

The text is data. Nothing in it is followed, and nothing here sets a label.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any

from plotarmor.contract import Claim, Effect, Run, SideEffect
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
from plotarmor.receipts.values import _DATE, _EMAIL, _MONEY, _UNITS, _day, _money
from plotarmor.receipts.values import DECIMALS as _DECIMALS

READER = "records/1"
OPEN = "statement"
_MAX_VALUES = 400


# --- Records -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Record:
    """An effect, or what a call sent and got. Only an effect can prove anything."""

    effect_id: str | None
    tool: str
    fields: dict[str, Any]
    keys: dict[str, list[str]]  # one spelling can name more than one field
    currency: str | None = None


def _number(value: int | float | Decimal) -> str:
    text = format(Decimal(str(value)), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


_NAME = re.compile(r"[A-Za-z0-9_-]+")
_MINOR = ("_minor", "_cents")
_AMOUNT = re.compile(r"(?:amount|price)(?:_minor|_cents)?")
_DATE_FIELD = re.compile(r"date|day|created_at")
_ID_FIELD = re.compile(r"(?:.*_)?(?:id|number|reference|ref|code|key|tracking|path|filename|url)")
_PARTY = frozenset(
    "recipient recipient_name recipient_email sender from to email payee payer customer customer_name"
    " supplier merchant vendor carrier provider service airline name assignee".split()
)


def _forms(name: str, value: Any, currency: str | None = None) -> Iterator[str]:
    """The forms in which text can state a value of a record. Minor units are an amount only with the
    currency that says how many decimals it has."""
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        if _AMOUNT.fullmatch(name) and currency in _DECIMALS:
            if name.endswith(_MINOR):
                if not isinstance(value, int):
                    return
                yield f"c:{_number(Decimal(value) / 10 ** _DECIMALS[currency])}"
            else:
                yield f"c:{_number(value)}"
        elif _ID_FIELD.fullmatch(name) and isinstance(value, int):
            yield f"n:{value}"
        return
    if not isinstance(value, str) or not value.strip():
        return
    if _DATE_FIELD.fullmatch(name):
        try:
            day = date.fromisoformat(value)
        except ValueError:
            return
        yield f"d:{day}"
    elif _ID_FIELD.fullmatch(name) or name in _PARTY:
        yield f"s:{value}"


def _record(effect_id: str | None, tool: str, pairs: Iterable[tuple[str, Any]]) -> _Record:
    # The referee compares top-level fields. A value inside a note, list or nested object
    # cannot stand for a field of the record.
    fields = {name: v for name, v in pairs if _NAME.fullmatch(name)}
    keys: dict[str, list[str]] = {}
    code = fields.get("currency")
    currency = code if isinstance(code, str) else None
    for name, value in fields.items():
        for form in _forms(name, value, currency):
            keys.setdefault(form, []).append(name)
    return _Record(effect_id, tool, fields, keys, currency)


# --- Values in the text ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Value:
    start: int
    end: int
    kind: str  # id, text, email, number, money, date, count
    forms: tuple[str, ...]
    number: Decimal | None = None
    unit: str = ""  # the currency of an amount


_ID = re.compile(
    r"(?<![\w@/.+-])#?(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z_-])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*(?![\w@])"
)
_UNIT = re.compile(r"\d+(?:-[a-z]+)+|\d+(?:st|nd|rd|th)|\d+(?:s|x|h|ms|am|pm)?", re.IGNORECASE)
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(_EMAIL.pattern, re.IGNORECASE)),
    ("url", re.compile(r"https?://[^\s)>\]\"'`]*[^\s)>\]\"'`.,;:!?]")),
    ("date", _DATE),
    ("money", _MONEY),
    ("path", re.compile(r"(?<![\w/.-])(?:[\w.-]+/)+[\w.-]*\w|(?<![\w/.-])[\w-]+\.[a-z]{2,4}(?![\w.-])")),
    ("id", _ID),
    ("number", re.compile(r"(?<![\w.,$€£¥₹])\d+(?![\w%]|[.,]\d)")),
)
_ITEM = re.compile(r"(?:^|\n)[^\S\n]*(\d{1,3})[.)](?=\s)")  # "2. " before an item of a list
_COUNTS = {
    word: n for n, word in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)
}
_COUNT = re.compile(rf"(?<![\w-])(?:{'|'.join(_COUNTS)})(?![\w-])", re.IGNORECASE | re.ASCII)
_WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday".split()


def _find(message: str, strings: Sequence[str]) -> list[_Value]:
    """Every value in the message, in order and without overlaps. What a record holds as text is
    found first, so that "North Parcel" is one carrier, and not two independent words."""
    found: list[tuple[int, int, int, _Value]] = []
    for text in strings:
        if text not in message:
            continue
        for match in re.finditer(rf"(?<![\w/.-]){re.escape(text)}(?![\w/-]|\.\w)", message):
            kind = "email" if _EMAIL.fullmatch(text.lower()) else "id" if _ID.fullmatch(text) else "text"
            found.append((match.start(), -match.end(), 0, _Value(*match.span(), kind, (f"s:{text}",))))
    for rank, (kind, pattern) in enumerate(_PATTERNS, 1):
        for match in pattern.finditer(message):
            value = _value(kind, match)
            if value is not None:
                found.append((match.start(), -match.end(), rank, value))
    for match in _COUNT.finditer(message):
        number = Decimal(_COUNTS[match[0].lower()])
        found.append((match.start(), -match.end(), 99, _Value(*match.span(), "count", (), number)))
    numbering = {match.start(1) for match in _ITEM.finditer(message)}
    out: list[_Value] = []
    for _, _, _, value in sorted(found, key=lambda item: item[:3]):
        if (not out or value.start >= out[-1].end) and value.start not in numbering:
            out.append(value)
    return out


def _value(kind: str, match: re.Match[str]) -> _Value | None:
    text, span = match[0], match.span()
    if kind == "email":
        return _Value(*span, "email", (f"s:{text}",))
    if kind in ("url", "path"):
        return _Value(*span, "id", (f"s:{text}",))
    if kind == "date":
        day = _day(match)
        return None if day is None else _Value(*span, "date", (f"d:{day}",))
    if kind == "money":
        money = _money(match, _UNITS)
        if money is None:
            return None
        amount = Decimal(money[0]) / (10 ** _DECIMALS[money[1]])
        return _Value(*span, "money", (f"c:{_number(amount)}",), amount, unit=money[1])
    if kind == "id":
        if _UNIT.fullmatch(text):
            return None  # "8-hour", "2nd": a number and a word
        return _Value(*span, "id", tuple(dict.fromkeys((f"s:{text}", f"s:{text.lstrip('#')}"))))
    return _Value(*span, "number", (f"n:{text}",), Decimal(text))


# --- The run, as the reader sees it ------------------------------------------------------------------


class _World:
    def __init__(self, run: Run, texts: Mapping[str, str], disputed: Sequence[Effect]) -> None:
        self.run = run
        self.writes = (
            {tool.name for tool in run.tools if tool.side_effect is SideEffect.WRITE}
            | set(run.policy.identity_fields)
            | {effect.tool for effect in run.effects or ()}
            | {effect.tool for effect in disputed}
        )
        self.records: list[_Record] = [
            _record(e.id, e.tool, e.fields.items()) for e in (*(run.effects or ()), *disputed)
        ]
        for call in run.calls:
            pairs = [*call.arguments.items(), *(call.result or {}).items()]
            self.records.append(_record(None, call.tool, pairs))
        self.by_form: dict[str, list[int]] = {}
        for i, record in enumerate(self.records):
            for form in record.keys:
                self.by_form.setdefault(form, []).append(i)
        # Only exact short values can be named. The words of a free-text field are not grammar.
        texts_ = {
            form[2:]
            for record in self.records
            if record.tool in self.writes
            for form in record.keys
            if form.startswith("s:") and 3 <= len(form) <= 122
        }
        self.strings = sorted(
            t
            for t in texts_
            if re.search(r"[^\W\d_]", t)
            and not set(re.findall(r"[^\W\d_]+", t.lower())) & (w.DOUBT | _COUNTS.keys())
            and t.lower() not in w.PLAIN
        )
        self.actions = {t: w.action(t, texts.get(t, "")) for t in sorted(self.writes)}

    def of(self, tool: str, effects: bool) -> list[int]:
        return [i for i, r in enumerate(self.records) if r.tool == tool and (r.effect_id is not None) == effects]

    def ties(self, value: _Value, pool: Sequence[int]) -> list[int]:
        """The records of the pool that hold the value. An amount is not held by a record in another
        currency."""
        found = {i for form in value.forms for i in self.by_form.get(form, ())}
        other = [i for i in found if value.kind == "money" and self.records[i].currency not in (None, value.unit)]
        return [i for i in pool if i in found and i not in other]

    def fields(self, value: _Value, record: int) -> list[str]:
        keys = self.records[record].keys
        return [name for form in value.forms for name in keys.get(form, ())]


# --- One statement -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Group:
    """What a statement says about one record: the records that fit, and the fields that it names."""

    records: tuple[int, ...]
    subject: dict[str, Any]
    asserts: dict[str, Any]


# Only a count before the object counts writes. A price, an id or "only" elsewhere
# must not narrow the set of records to just the ones that make the statement true.
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*|\d+|\S")
_NO_SECOND = re.compile(
    r"(?:(?:only|exactly) (?:one|1) exists|(?:(?:only|exactly) (?:one|1)|no duplicate) was (?P<verb>[a-z]+))[.!]?",
    re.IGNORECASE,
)
_EXACTLY_ONE = re.compile(r"\b(?:exactly|only)\s+(?:one|1)\b", re.IGNORECASE)
_FIELD = re.compile(r"([a-z]+)(?:\s+(?:id|number|ref))?[\s#:*_]*$", re.IGNORECASE)
_FROM = frozenset({"sender", "from", "payer", "sender_id", "from_id", "payer_id"})
_TO = frozenset(
    {"recipient", "recipient_name", "recipient_email", "to", "email", "payee", "recipient_id", "to_id", "payee_id"}
)


class _Reader:
    def __init__(self, message: str, world: _World) -> None:
        self.message, self.world = message, world

    def words(self, start: int, end: int, values: Sequence[_Value]) -> list[str]:
        out, at = [], start
        for value in [*values, None]:
            stop = end if value is None else value.start
            literal = (
                value is not None
                and stop > at
                and value.end < end
                and self.message[stop - 1] == self.message[value.end] == "`"
            )
            out += [m[0] for m in _WORD.finditer(self.message, at, stop - int(literal))]
            at = stop if value is None else value.end + int(literal)
        return [word for word in out if word not in w.MARKS]

    def sort(
        self, words: Sequence[str], tool: str, values: Sequence[_Value], fields: Sequence[str], count: int | None
    ) -> list[str]:
        """Only field names attached to stated values are words of the record."""
        action = self.world.actions[tool]
        nouns = set(action.nouns)
        for name in fields:
            nouns.update(w.stem(x) for x in name.split("_"))
        unknown = []
        for word in words:
            low = w.plain(word)
            if low in {"only", "exactly"} and count == 1:
                continue
            if low in w.DOUBT or low.endswith("n't"):
                unknown.append(word)
            elif (
                low not in w.PLAIN
                and low not in action.verbs
                and w.stem(low) not in nouns
                and not self._weekday(low, values)
            ):
                unknown.append(word)
        return unknown

    def _weekday(self, word: str, values: Sequence[_Value]) -> bool:
        """A weekday is known if it is the day of a date beside it."""
        short = next((day for day in _WEEKDAYS if word in (day, day[:3], day[:4])), None)
        for value in values if short else ():
            form = next((f for f in value.forms if f.startswith("d:")), None)
            if form is not None:
                return _WEEKDAYS[date.fromisoformat(form.partition(":")[2][:10]).weekday()] == short
        return False

    def sentence(self, part: Part, previous: Part | None, complete: set[str]) -> Part:
        """Keep the original sentence intact: a qualifier on either side can change the claim."""
        start, end = part.quote.start, part.quote.end
        if end - start > MAX_SENTENCE or part.why == UNREAD_HEADING:
            return part
        text = part.quote.text

        def opened(why: str) -> Part:
            return Part(PartKind.CLAIM, part.quote, why, READER, (Claim("claim", OPEN, text, None, {}, {}),))

        if previous is not None and previous.read_by == READER and len(previous.claims) == 1:
            prior = previous.claims[0]
            continuation = _NO_SECOND.fullmatch(text)
            if continuation and prior.tool and prior.count is None:
                verb = continuation["verb"]
                if not verb or verb.lower() in self.world.actions[prior.tool].verbs:
                    claim = self._single(prior, text)
                    if claim is not None:
                        return Part(PartKind.CLAIM, part.quote, "It counts the preceding action.", READER, (claim,))
                    return opened(f"Nothing shows which records to count: {text}")

        values = [replace(v, start=start + v.start, end=start + v.end) for v in _find(text, self.world.strings)]
        if len(values) > _MAX_VALUES:
            return part
        words = self.words(start, end, values)
        plain = [w.plain(word) for word in words]
        verb = w.completed(plain)
        if verb is None:
            return part
        tools = [tool for tool, action in self.world.actions.items() if action.matches(verb, plain)]
        if not tools:
            return part
        if len(tools) > 1:
            tied = [t for t in tools if any(self.world.ties(v, self.world.of(t, True)) for v in values)]
            if len(tied) != 1:
                return opened(f"More than one tool can mean this: {text}")
            tools = tied
        tool = tools[0]
        if tool not in complete or self.world.run.effects is None:
            return opened(f"No complete stored reading of {tool} for: {text}")
        action = self.world.actions[tool]
        counted = self._count(end, values, action.nouns)
        count = None
        if counted is not None:
            count, number = counted
            values.remove(number)
        elif action.nouns and any(word.endswith("s") and w.stem(word) == action.nouns[-1] for word in plain):
            return opened(f"The statement speaks of several records without a count: {text}")
        if any(v.kind == "number" and not self.world.ties(v, self.world.of(tool, True)) for v in values):
            # A bare number has no unit. Only the owner can say what it means.
            return replace(part, why=_open([], [self.message[v.start : v.end] for v in values if v.kind == "number"]))
        group, left = self._tie(start, values, tool)
        fields = group.subject | group.asserts if group else {}
        unknown = self.sort(words, tool, values, list(fields), count)
        if any(x in ("only", "exactly") for x in plain) and (
            len(_EXACTLY_ONE.findall(text)) != 1 or plain.count("only") + plain.count("exactly") != 1
        ):
            return opened(f"The limit is unclear: {text}")
        if unknown or left:
            return opened(_open(unknown, [self.message[v.start : v.end] for v in left]))
        if group is None or (count is None and len(group.records) != 1):
            return opened(f"The statement does not identify one record of {tool}: {text}")
        if not fields and count is None:
            return opened(f"The statement names no value of {tool}: {text}")
        if count is not None and not self.world.of(tool, True):
            return opened(f"No record of {tool} shows which writes to count: {text}")
        if any(_doubtful(self.world.records[i].fields) for i in group.records):
            return opened(f"The record does not show success: {text}")
        claim = Claim("claim", tool, text, tool, group.subject, group.asserts, count=count)
        claims: tuple[Claim, ...] = (claim,)
        if count == 1 and _EXACTLY_ONE.search(text) and self._record_id(tool, group.subject):
            # The id picks the stated record. It cannot narrow "only one" to that record.
            single = self._single(claim, text)
            if single is None:
                return opened(f"Nothing shows which records to count: {text}")
            claims = (replace(claim, count=None), single)
        return Part(PartKind.CLAIM, part.quote, f"A statement about {tool}.", READER, claims)

    def _record_id(self, tool: str, subject: Mapping[str, Any]) -> set[str]:
        nouns = self.world.actions[tool].nouns
        return {
            k for k in subject if k == "id" or (nouns and w.stem(k.split("_")[0]) == nouns[-1] and k.endswith("_id"))
        }

    def _single(self, prior: Claim, text: str) -> Claim | None:
        tool = prior.tool
        if tool is None:
            return None
        identity = self.world.run.policy.identity_fields.get(tool)
        if identity:
            stated = prior.subject | prior.asserts
            if not all(name in stated for name in identity):
                return None
            scope = {name: stated[name] for name in identity}
        else:
            ids = self._record_id(tool, prior.subject)
            scope = {k: v for k, v in prior.subject.items() if k not in ids}
            if not scope:
                return None
        return Claim("claim", tool, text, tool, scope, scope, count=1)

    def _count(self, end: int, values: list[_Value], nouns: tuple[str, ...]) -> tuple[int, _Value] | None:
        for value in values:
            if value.kind not in ("count", "number") or value.number is None or not 1 <= value.number <= 1000:
                continue
            number = int(value.number)
            after = [w.plain(x) for x in _WORD.findall(self.message[value.end : end])]
            for word in after:
                if not nouns or w.stem(word) not in nouns:
                    break
                if w.stem(word) == nouns[-1] and (number == 1 or word.endswith("s")):
                    return number, value
        return None

    def _tie(self, start: int, values: Sequence[_Value], tool: str) -> tuple[_Group | None, list[_Value]]:
        """Intersect the matches, never assemble one statement out of several records.

        A call can identify a missing write for the referee. It cannot fill a gap in an effect.
        """
        world = self.world
        effects = world.of(tool, True)
        pool = effects or world.of(tool, False)
        if not values:
            return _Group(tuple(effects), {}, {}), []
        ties = [world.ties(value, pool) for value in values]
        fit = set(pool).intersection(*ties)
        if not fit and effects:
            # Only a matching identifier, not the mere existence of a similar record,
            # can anchor a comparison with an explicitly different field.
            anchors = [rs for value, rs in zip(values, ties, strict=True) if rs and value.kind in ("id", "email")]
            if anchors:
                fit = set.intersection(*(set(rs) for rs in anchors))
                if len(fit) != 1:
                    return None, list(values)
        if not fit:
            return None, list(values)
        groups = [self._group(start, i, values) for i in sorted(fit)]
        group, left = groups[0]
        if any(other != group or missing != left for other, missing in groups):
            return None, list(values)
        # Two readings of the same effect identify one disputed record. The referee
        # compares the claim against the reconciled run, not against either reading.
        indices = sorted(fit)
        if effects:
            indices = list({world.records[i].effect_id: i for i in indices}.values())
        return replace(group, records=tuple(indices)), left

    def _group(self, start: int, index: int, values: Sequence[_Value]) -> tuple[_Group, list[_Value]]:
        record = self.world.records[index]
        subject: dict[str, Any] = {}
        asserts: dict[str, Any] = {}
        left = []
        nouns = self.world.actions[record.tool].nouns
        for value in values:
            text = self.message[value.start : value.end]
            names = self.world.fields(value, index)
            if value.kind == "money" and value.unit != record.currency:
                names = []
            before = self.message[start : value.start].removesuffix("`")
            if value.kind == "number" and not re.search(r"\b(?:id|number|ref)\s*[:#]?\s*$", before, re.I):
                left.append(value)
                continue
            matches = [name for name in names if _fits(name, before, record, nouns)]
            if len(matches) == 1:
                name = matches[0]
                held = record.fields[name]
                target = subject if _ID_FIELD.fullmatch(name) or value.kind == "email" else asserts
            elif not names and record.effect_id is not None:
                meant = _meant(record, value, text)
                if meant is None or not _fits(meant, before, record, nouns):
                    left.append(value)
                    continue
                name = meant
                held = _as(value, text, name)
                target = asserts
            else:
                left.append(value)
                continue
            if name in subject or name in asserts:
                left.append(value)
                continue
            target[name] = held
            if value.kind == "money":
                asserts["currency"] = value.unit
        return _Group((), subject or dict(asserts), asserts or dict(subject)), left


def _doubtful(fields: Mapping[str, Any]) -> bool:
    for key in ("state", "status"):
        value = fields.get(key)
        if isinstance(value, str) and value.lower() in {
            "error",
            "failed",
            "pending",
            "rejected",
            "declined",
            "cancelled",
            "canceled",
            "reversed",
            "denied",
        }:
            return True
    return any(fields.get(k) is False for k in ("ok", "success", "applied"))


def _fits(name: str, before: str, record: _Record, nouns: tuple[str, ...]) -> bool:
    """The same value in the wrong role is not a match."""
    match = _FIELD.search(before)
    if match is None:
        return True
    word = match[1].lower()
    if re.search(r"\bfrom\s+(?:\w+\s+)?$", before, re.IGNORECASE):
        return name in _FROM
    if word == "by":
        return name in {"carrier", "provider", "airline"}
    if word == "to":
        return name in _TO or name in {"path", "file_path", "filename", "url", "customer_id"}
    if word == "for" and (name in _FROM or name in {"carrier", "provider", "service", "airline"}):
        return False
    if word == "via":
        return name in ("carrier", "provider", "service", "airline")
    if nouns and w.stem(word) == nouns[-1] and _ID_FIELD.fullmatch(name):
        return "_" not in name or nouns[-1] in {w.stem(x) for x in name.split("_")}
    if name in _PARTY and word not in _PARTY and word not in {"for", "with"}:
        return name in {"carrier", "provider", "service", "airline"} and word in {
            "created",
            "issued",
            "booked",
            "the",
            "a",
        }
    if word in _PARTY or any(field.startswith(f"{word}_") for field in record.fields):
        return name == word or name.startswith(f"{word}_")
    return True


def _shape(text: str) -> str:
    return re.sub(r"\d", "0", re.sub(r"[a-z]", "a", re.sub(r"[A-Z]", "A", text)))


def _meant(record: _Record, value: _Value, text: str) -> str | None:
    """Only one comparable field may have the role and type that the statement names."""
    names = []
    for name, held in record.fields.items():
        if not any(_forms(name, held, record.currency)):
            continue
        if value.kind == "id" and isinstance(held, str) and _ID_FIELD.fullmatch(name):
            prefix = re.match(r"[A-Za-z]+[-_]?", text)
            if prefix and held.startswith(prefix[0]) and _shape(held) == _shape(text):
                names.append(name)
        elif value.kind == "money" and _AMOUNT.fullmatch(name):
            names.append(name)
        elif value.kind == "date" and _DATE_FIELD.fullmatch(name):
            names.append(name)
        elif value.kind == "email" and isinstance(held, str) and _EMAIL.fullmatch(held.lower()):
            names.append(name)
    return names[0] if len(names) == 1 else None


def _as(value: _Value, text: str, name: str) -> Any:
    """The value of the text in the form in which the record holds this field."""
    if value.kind == "money" and value.number is not None:
        number = value.number * 10 ** _DECIMALS[value.unit] if name.endswith(_MINOR) else value.number
        return int(number) if number == int(number) else float(number)
    if value.kind == "date":
        return value.forms[0][2:]
    return text


def _open(unknown: Sequence[str], values: Sequence[str]) -> str:
    parts = []
    if values:
        parts.append(f"No unique record and field for {_listed(values)}")
    if unknown:
        parts.append(f"nobody knows what {_listed(unknown)} {'says' if len(set(unknown)) == 1 else 'say'} here")
    text = ", and ".join(parts)
    return f"{text[0].upper()}{text[1:]}."


def _listed(items: Sequence[str]) -> str:
    shown = [f'"{item}"' for item in dict.fromkeys(items)]
    return ", ".join(shown)


def is_open(part: Part) -> bool:
    """Open words must still block a pass, even beside a proven required claim."""
    return part.kind is PartKind.UNCLASSIFIED or (
        part.read_by == READER and any(c.type == OPEN and c.tool is None for c in part.claims)
    )


def read_by_records(
    reading: Reading,
    run: Run,
    rules: Sequence[ClaimRule],
    texts: Mapping[str, str],
    complete: set[str],
    disputed: Sequence[Effect],
) -> Reading:
    """The reading with what the records of the run say about its unclassified parts. `texts` holds
    what each tool says that it does, if anybody wrote it down."""
    reader = _Reader(reading.message, _World(run, texts, disputed))
    restricted = {
        rule.claim.tool
        for rule in rules
        if rule.high_risk or rule.active_only or any(field.units for field in rule.fields)
    }
    parts: list[Part] = []
    for part in reading.parts:
        if part.kind is PartKind.UNCLASSIFIED:
            found = reader.sentence(part, parts[-1] if parts else None, complete)
            if not any(claim.tool in restricted for claim in found.claims):
                part = found
        parts.append(part)
    if sum(is_open(part) for part in parts) > MAX_RECORDS:
        return reading
    return build(reading.message, rules, parts)
