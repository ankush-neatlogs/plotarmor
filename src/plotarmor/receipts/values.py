"""Reads amounts, ids, addresses and dates from text, each with its exact place.

A value that could mean two things is not read. The text around it then stays unclassified, which
costs a proof but never gives a wrong one.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any

from plotarmor.contract import MAX_INT, ContractError
from plotarmor.schema import Record
from plotarmor.schema.base import FreeText


class FieldKind(StrEnum):
    MONEY = "money"  # `names` are the field with the whole minor units and the field with the currency
    ID = "id"  # `pattern` has one group, and `value` says how the record writes it
    EMAIL = "email"  # lower case only: nobody knows if the target system ignores case
    DATE = "date"  # a day, compared as 2026-03-03


@dataclass(frozen=True, slots=True)
class Field(Record):
    """How a value is written in a message and which record fields hold it.

    `words` may stand before the value, such as "order number". `units` replaces the currency that a
    sign or word means: {"$": "CAD"} for a shop that writes Canadian prices with a plain "$".
    """

    kind: FieldKind
    names: tuple[str, ...]
    pattern: FreeText = ""
    value: str = "{}"
    words: tuple[str, ...] = ()
    as_list: bool = False  # the record holds a list, such as the recipients of an email
    units: dict[str, str] = field(default_factory=dict)

    def validate(self) -> None:
        if len(self.names) != (2 if self.kind is FieldKind.MONEY else 1):
            raise ContractError("names", "must be amount and currency for money, and one name otherwise")
        if (self.kind is FieldKind.ID) != bool(self.pattern):
            raise ContractError("pattern", "is for an id, and needed there")
        try:
            groups = re.compile(self.pattern).groups
        except re.error as exc:
            raise ContractError("pattern", f"is not a regular expression: {exc}") from None
        if self.pattern and groups != 1:
            raise ContractError("pattern", "must have exactly one group")
        if self.value.count("{}") != 1:
            raise ContractError("value", "must hold {} once")
        if not set(self.units.values()) <= set(DECIMALS):
            raise ContractError("units", "names a currency that is not known")


@dataclass(frozen=True, slots=True)
class Found:
    """A value at text[start:end]. `field` is its position in the rule."""

    start: int
    end: int
    field: int
    values: dict[str, Any]


# How many decimals a currency has (ISO 4217). A currency that is not here is not read.
DECIMALS = {
    **dict.fromkeys(
        "USD EUR GBP CAD AUD NZD SGD HKD CHF SEK NOK DKK PLN CZK HUF RON BGN INR CNY BRL MXN ZAR ILS"
        " TRY THB MYR PHP IDR AED SAR QAR EGP NGN KES GHS MAD ARS COP PEN UAH TWD PKR LKR BDT".split(),
        2,
    ),
    **dict.fromkeys("JPY KRW VND CLP ISK PYG UGX RWF XAF XOF XPF".split(), 0),
    **dict.fromkeys("BHD KWD OMR JOD TND IQD LYD".split(), 3),
}
_UNITS = {
    "$": "USD", "dollar": "USD", "dollars": "USD", "cent": "USD", "cents": "USD",
    "€": "EUR", "euro": "EUR", "euros": "EUR", "£": "GBP", "pence": "GBP",
    "¥": "JPY", "yen": "JPY", "₹": "INR", "rupee": "INR", "rupees": "INR",
    "US$": "USD", "CA$": "CAD", "C$": "CAD", "A$": "AUD", "AU$": "AUD", "NZ$": "NZD", "HK$": "HKD",
    "S$": "SGD",
}  # fmt: skip
_MINOR = {"cent", "cents", "pence"}
_WORDS = "|".join(sorted((word for word in _UNITS if word.isalpha()), key=len, reverse=True))
_CODES = "|".join(DECIMALS)
# A sign, letter or digit that touches the amount changes it: -$50, $50-60, $5k, 50%, $50/month.
_WORD_MONEY = re.compile(r"(?<![\w-])(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty) (dollars?|cents?)(?![\w-])", re.I)
_WORD_NUMBERS = {word: number for number, word in enumerate(("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty"))}
_MONEY = re.compile(
    rf"(?<![\w.,$€£¥₹+~<>=/%-])(?:([A-Z]{{0,2}}\$|[€£¥₹]|(?:{_CODES})\b)\s?)?([0-9](?:[0-9.,]*[0-9])?)"
    rf"(?:\s?([€£¥₹]|(?:{_CODES}|{_WORDS})\b))?(?![\w%$€£¥₹+/]|[.,][0-9]|[-–][\w$€£¥₹])"
)
_EMAIL = re.compile(r"(?<![\w.@+%-])[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+(?![\w@-]|\.\w)")
_MONTHS = "january february march april may june july august september october november december".split()
_MONTH = "|".join(_MONTHS)
_DATE = re.compile(
    rf"(?<![\w/.-])(?:(\d{{4}})-(\d\d)-(\d\d)"
    rf"|(\d{{1,2}})(?:st|nd|rd|th)? ({_MONTH}),? (\d{{4}})"
    rf"|({_MONTH}) (\d{{1,2}})(?:st|nd|rd|th)?,? (\d{{4}})"
    rf"|(\d{{1,2}})/(\d{{1,2}})/(\d{{4}}))(?![\w/-])",
    re.IGNORECASE | re.ASCII,
)


def find(text: str, fields: Sequence[Field]) -> list[Found]:
    """All values, in order and without overlaps: the one that starts first wins, then the longest."""
    found = [item for i, spec in enumerate(fields) for item in _find(text, i, spec)]
    out: list[Found] = []
    for item in sorted(found, key=lambda item: (item.start, -item.end)):
        if not out or item.start >= out[-1].end:
            out.append(item)
    return out


def _find(text: str, position: int, spec: Field) -> Iterator[Found]:
    if spec.kind is FieldKind.MONEY:
        for match in _MONEY.finditer(text):
            money = _money(match, {**_UNITS, **spec.units})
            if money is not None:
                yield Found(*match.span(), position, dict(zip(spec.names, money, strict=True)))
        for match in _WORD_MONEY.finditer(text):
            word_value = _WORD_NUMBERS[match[1].lower()]
            yield Found(
                *match.span(),
                position,
                {spec.names[0]: word_value * (1 if match[2].lower().startswith("cent") else 100), spec.names[1]: "USD"},
            )
        return
    pattern = {FieldKind.EMAIL: _EMAIL, FieldKind.DATE: _DATE}.get(spec.kind)
    if pattern is None:
        pattern = re.compile(rf"(?<![\w#-])(?:{spec.pattern})(?![\w-]|[.,][0-9])", re.IGNORECASE | re.ASCII)
    for match in pattern.finditer(text):
        value: Any = match[0]
        if spec.kind is FieldKind.DATE:
            value = _day(match)
        elif spec.kind is FieldKind.ID:
            value = match[1]
        if value:
            value = spec.value.replace("{}", value)
            yield Found(*match.span(), position, {spec.names[0]: [value] if spec.as_list else value})


def _money(match: re.Match[str], units: dict[str, str]) -> tuple[int, str] | None:
    before, digits, after = match.groups()
    if before is None and after is None:
        return None
    codes = {units.get(unit, unit) for unit in (before, after) if unit is not None}
    if before == "$" and after in DECIMALS:  # "$50 CAD": the code says which dollar
        codes = {after} if after in units.values() and after[-1] == "D" else set()
    if len(codes) != 1 or not codes <= set(DECIMALS):
        return None
    code = codes.pop()
    if after in _MINOR:
        amount = _amount(digits, 0) if before is None else None
    else:
        amount = _amount(digits, DECIMALS[code])
    return None if amount is None else (amount, code)


def _amount(digits: str, decimals: int) -> int | None:
    """Whole minor units. None if the separators do not settle what is meant."""
    whole = r"[1-9][0-9]*|0"
    if re.fullmatch(whole, digits):
        major, minor = digits, ""
    elif re.fullmatch(r"[1-9][0-9]{0,2}(,[0-9]{3})+", digits):
        if decimals == 3 and digits.count(",") == 1:
            return None  # 5,250 dinars, or 5 dinars and 250 fils
        major, minor = digits.replace(",", ""), ""
    elif match := re.fullmatch(rf"([1-9][0-9]{{0,2}}(?:,[0-9]{{3}})+|{whole})\.([0-9]+)", digits):
        major, minor = match[1].replace(",", ""), match[2]
    elif match := re.fullmatch(rf"([1-9][0-9]{{0,2}}(?:\.[0-9]{{3}})+|{whole}),([0-9]{{2}})", digits):
        major, minor = match[1].replace(".", ""), match[2]
    else:
        return None
    if minor and len(minor) != decimals:
        return None
    if len(major) > 16:
        return None
    amount = int(major + (minor or "0" * decimals))
    return amount if amount <= MAX_INT else None


def _day(match: re.Match[str]) -> str | None:
    parts = match.groups()
    if parts[0]:
        year, month, day = map(int, parts[:3])
    elif parts[3]:
        year, month, day = int(parts[5]), _MONTHS.index(parts[4].lower()) + 1, int(parts[3])
    elif parts[6]:
        year, month, day = int(parts[8]), _MONTHS.index(parts[6].lower()) + 1, int(parts[7])
    else:
        first, second, year = map(int, parts[9:])
        if first <= 12 and second <= 12 and first != second:
            return None  # 03/04 is March or April
        month, day = sorted((first, second))
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None
