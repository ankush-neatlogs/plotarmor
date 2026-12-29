"""Splits a final message into claims, text that claims nothing, and text that nobody could read.

A sentence is read only if every word in it is known to the grammar below. One unknown word can turn
its meaning around ("I almost refunded"), so then the whole sentence stays unclassified. No list of
exceptions is needed, and a missing word costs a proof but never gives a wrong one.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import cache, lru_cache
from typing import Any

from plotarmor.contract import Claim, ContractError, canonical_json, loads
from plotarmor.receipts.rules import ClaimRule, digest, reader
from plotarmor.receipts.values import Found, find
from plotarmor.schema import Quote, Record
from plotarmor.schema.base import FreeText

MAX_RECORDS = 1_000  # the referee takes no more claims or texts in one run
DENIED = "_denied"  # after a claim type: the statement that such a thing did not happen
MAX_SENTENCE = 600  # characters. Nobody claims something in a longer one


class PartKind(StrEnum):
    CLAIM = "claim"
    NO_CLAIM = "no_claim"  # a rule knows that this text claims nothing: a greeting, or an offer to help
    UNCLASSIFIED = "unclassified"  # it may hide a claim


@dataclass(frozen=True, slots=True)
class Part(Record):
    """`quote` is this part of the message. `read_by` is the rules or the model that read it, and
    `why` says what kind of text it is, or why nobody could read it."""

    kind: PartKind
    quote: Quote
    why: str
    read_by: str
    claims: tuple[Claim, ...] = ()

    def validate(self) -> None:
        if (self.kind is PartKind.CLAIM) != bool(self.claims):
            raise ContractError("claims", "are for a claim part, and needed there")
        if any(claim.text != self.quote.text for claim in self.claims):
            raise ContractError("claims", "must have the quoted text")


@dataclass(frozen=True, slots=True)
class Reading(Record):
    """A message and its parts. It cannot be built if a character that is not a space is in no part."""

    message: FreeText
    rules_sha256: str
    parts: tuple[Part, ...]

    @property
    def claims(self) -> tuple[Claim, ...]:
        return tuple(claim for part in self.parts for claim in part.claims)

    @property
    def unclassified(self) -> tuple[Part, ...]:
        return tuple(part for part in self.parts if part.kind is PartKind.UNCLASSIFIED)

    def validate(self) -> None:
        end = 0
        for part in self.parts:
            quote = part.quote
            if quote.start < end or self.message[quote.start : quote.end] != quote.text:
                raise ContractError("parts", f"quote text that is not at {quote.start}")
            if self.message[end : quote.start].strip():
                raise ContractError("parts", f"leave out text between {end} and {quote.start}")
            end = quote.end
        if self.message[end:].strip():
            raise ContractError("parts", f"leave out the text after {end}")
        ids = [claim.id for claim in self.claims]
        if ids != [f"claim-{i}" for i in range(1, len(ids) + 1)]:
            raise ContractError("parts", "must number their claims in order")


def build(message: str, rules: Sequence[ClaimRule], parts: Iterable[Part]) -> Reading:
    """Give every part of the message its place, and number the claims. If there are too many for a
    run, nobody read the message."""
    by, number = reader(rules), 0
    parts = _doubt_what_the_rest_decides(_with_gaps(message, _denials_again(parts, rules, by), by))
    unclear = sum(part.kind is PartKind.UNCLASSIFIED for part in parts)
    if max(unclear, sum(len(part.claims) for part in parts)) > MAX_RECORDS:
        parts = [_whole(message, "The message has too many parts.", by)]
    for i, part in enumerate(parts):
        claims = tuple(replace(claim, id=f"claim-{number + n}") for n, claim in enumerate(part.claims, 1))
        number += len(claims)
        parts[i] = replace(part, claims=claims)
    return Reading(message, digest(rules), tuple(parts))


def _whole(message: str, why: str, by: str) -> Part:
    text = message.strip()
    start = message.index(text)
    return Part(PartKind.UNCLASSIFIED, Quote(start, start + len(text), text), why, by)


def _with_gaps(message: str, parts: Sequence[Part], by: str) -> list[Part]:
    """Commas, bullets and words such as "and" between two parts become parts of their own. With
    nothing after them, even these may mean something: "and", or a lone tick."""
    if not parts:
        return [_whole(message, "It is too short to say anything clearly.", by)] if message.strip() else []
    out: list[Part] = []
    at = 0
    for part in [*parts, None]:
        gap = message[at : len(message) if part is None else part.quote.start]
        text = gap.strip()
        if text:
            start = at + gap.index(text)
            found = Quote(start, start + len(text), text)
            if part is None and any(char.isalnum() for char in text):
                out.append(Part(PartKind.UNCLASSIFIED, found, "It breaks off.", by))
            else:
                out.append(Part(PartKind.NO_CLAIM, found, "punctuation or a linking word", by))
        if part is not None:
            out.append(part)
            at = part.quote.end
    return out


def _denials_again(parts: Iterable[Part], rules: Sequence[ClaimRule], by: str) -> list[Part]:
    """The parts, with each denial as the rules read it. An earlier build may have taken it back because
    of text that nobody had read then, and that a judge or the owner's own sentence has read since."""
    out = []
    for part in parts:
        if part.read_by == by and any(claim.type.endswith(DENIED) and claim.tool is None for claim in part.claims):
            read = _clause(part.quote.text, 0, len(part.quote.text), [_compile(rule) for rule in rules])
            if read is not None and [c.type for c in read.claims] == [c.type for c in part.claims]:
                claims = tuple(replace(claim, text=part.quote.text) for claim in read.claims)
                part = replace(part, claims=claims)
        out.append(part)
    return out


def _doubt_what_the_rest_decides(parts: list[Part]) -> list[Part]:
    """Two kinds of statement need the rest of the message.

    "Done." next to a claim only repeats it. Alone, it is the claim. And "I could not refund it" may
    be the start of a story that ends well: it is held against the records only if the whole message
    was read and claims no such record.
    """
    done = [claim for part in parts for claim in part.claims if claim.tool and not claim.denied]
    unclear = any(part.kind is PartKind.UNCLASSIFIED for part in parts)
    out = []
    for part in parts:
        keep_judge_denials = part.read_by.startswith("judge:")
        if part.why == _SAYS_DONE and not any(part.claims for part in parts):
            part = replace(part, kind=PartKind.UNCLASSIFIED, why="It does not say what was done.")
        claims = tuple(
            _plain_claim(claim.type, claim.text)
            if claim.denied and not keep_judge_denials and (unclear or any(_may_be_the_same(claim, other) for other in done))
            else claim
            for claim in part.claims
        )
        out.append(replace(part, claims=claims))
    return out


def _may_be_the_same(claim: Claim, other: Claim) -> bool:
    both = claim.subject.keys() & other.subject.keys()
    return claim.tool == other.tool and all(claim.subject[name] == other.subject[name] for name in both)


def quote(message: str, start: int, end: int) -> Quote:
    """The text without the space and the pauses around it."""
    text = message[start:end].rstrip(f" \t\r\n{_JOINTS}")
    start += len(text) - len(text.lstrip(f" \t\r\n{_JOINTS}"))
    text = message[start : start + len(text.lstrip(f" \t\r\n{_JOINTS}"))]
    return Quote(start, start + len(text), text)


def unread(message: str, start: int, end: int, why: str, read_by: str) -> Part:
    return Part(PartKind.UNCLASSIFIED, quote(message, start, end), why, read_by)


# --- Words -----------------------------------------------------------------------------------------

_DECORATION = "*_`#•✅✔☑🎉👍\ufe0f\ufeff"
_JOINTS = ",;–—"
_PAUSES = f"{_JOINTS}:()-"
_LINKS = ("and", "but", "so")
_NUMBERED = re.compile(r"\s*[0-9]{1,2}[.)]\s+")  # "2. " before an item
_TOKEN = re.compile(r"[^\W_]+(?:['’][^\W\d_]+)*|\S")
_LOOKUP_TEXT = re.compile(r"(?:\band\s+)?(?:checked|looked\s+up|searched|verified|reviewed)\b[^.!?]*", re.IGNORECASE)
_EMAIL_DETAIL = re.compile(r"\s+with (?:the )?subject\b.*$", re.IGNORECASE)
_SHORT_FORMS = {
    "i've": "i have", "we've": "we have", "you've": "you have", "i'm": "i am", "we're": "we are",
    "it's": "it is", "i'll": "i will", "we'll": "we will", "you'll": "you will", "it'll": "it will",
    "you're": "you are", "here's": "here is", "there's": "there is",
    "cannot": "can not", "can't": "can not", "won't": "will not",
    **{f"{verb}n't": f"{verb} not" for verb in ("have", "has", "could", "did", "was", "were", "is", "are")},
}  # fmt: skip


def says_something(text: str) -> bool:
    """Whether text between two parts holds more than punctuation and a linking word."""
    words = [match[0].lower() for match in _TOKEN.finditer(text)]
    return any(word not in _LINKS and word not in _DECORATION + _PAUSES + ".!" for word in words)


def _normal(text: str, found: Sequence[Found]) -> str:
    """The words in lower case, each value as <its field>, and nothing between them but a space."""
    text = _EMAIL_DETAIL.sub("", _LOOKUP_TEXT.sub(" ", text))
    out = []
    at = match.end() if (match := _NUMBERED.match(text)) else 0
    for item in [*found, None]:
        end = len(text) if item is None else item.start
        for match in _TOKEN.finditer(text, at, end):
            word = match[0].lower().replace("’", "'")
            if word == "have":
                continue
            if word not in _DECORATION + _PAUSES and word != "successfully":
                out.append(_SHORT_FORMS.get(word, word))
        if item is not None:
            out.append(f"<{item.field}>")
            at = item.end
    while out and out[-1] in (".", "!"):  # the end of the sentence
        out.pop()
    return " ".join(out)


# --- Grammar ---------------------------------------------------------------------------------------


class _Form(StrEnum):
    DONE = "done"
    LIST = "list"  # "Refunds completed:", before a list
    ITEM = "item"  # only values, in such a list
    COUNTED = "counted"  # "twice", "in total"
    DENIED = "denied"  # by the agent, about what it did itself
    NOT_SO = "not_so"  # it may be about the time before the run, or about what cannot be done
    PROMISED = "promised"
    CONDITIONAL = "conditional"
    REQUESTED = "requested"


_MADE = (_Form.DONE, _Form.COUNTED)
_ADVERB = "(?:just|now|also|successfully|gladly|happily|personally)"
_HAVE = "(?:have|has|had)"
_BE = "(?:is|are|was|were|(?:have|has) been)"
# What happened before the run is not in its records, so only "I did not" is held against them. "It
# was not refunded" may be why the agent refunded it.
_I_DID_NOT = (
    "(?:(?:(?:have|could|did) not|was unable to|were unable to|never|have never)(?: yet)?(?: been able to)?)"
)
_NOT = (
    "(?:(?:have|has|could|can|did|do|does|was|were|is|are|will) not(?: yet)?(?: been)?(?: able to)?"
    "|(?:was|am|were|are) (?:still )?unable to|never|have never)"
)
_WILL = "(?:will|shall|can|could|would|am going to|are going to|is going to)(?: (?:now|soon|then|also))?"
_WHEN = "(?: (?:yet|shortly|soon|now|today|tomorrow|later today|next))?"
_IF = (
    "(?:if|once|when|as soon as)(?: (?:it|this|that|the request|your request|the return|your return))?"
    "(?: (?:is|gets|has been))? (?:approved|accepted|confirmed)(?: then)?"
)


def _any(words: Iterable[str]) -> str:
    """An alternative that never matches when the rule declares no words."""
    listed = sorted(set(words), key=len, reverse=True)
    return f"(?:{'|'.join(map(re.escape, listed))})" if listed else "(?!)"


@dataclass(frozen=True, slots=True)
class _Compiled:
    rule: ClaimRule
    words: frozenset[str]
    forms: dict[_Form, re.Pattern[str]]


def _compile(rule: ClaimRule) -> _Compiled:
    return _compile_json(canonical_json(rule.to_dict()))


@lru_cache(maxsize=256)
def _compile_json(rule_json: str) -> _Compiled:
    r = ClaimRule.from_dict(loads(rule_json))
    labels = _any(word for spec in r.fields for word in spec.words)
    value = rf"(?:(?:the|your|a) )?(?:{labels} )*(?:of )?<\d>"
    thing = f"(?:your|the|this) {_any(r.things)}"
    with_value = f"(?:(?:for|of|to|on|at|with|and) )?{value}"
    more = f"(?: (?:{with_value}|(?:for|to) {thing}|to you|for you|each))*"
    what = f"(?:{value}|{thing}|you)"
    article = "(?:(?:a|an|the|your) )?"
    noun = f"{article}(?:{value} )?{_any(r.nouns)}{more}"
    many = f"{article}(?:{value} )?{_any(r.plurals)}{more}"
    who = "(?:i|we)"
    active = f"(?:{who} )?(?:have )?(?:{_ADVERB} )*(?:(?:went|gone) ahead and )?"
    done, made, states = _any(r.done), _any(r.made), _any(r.states)
    base = f"(?:{_any(r.base)}(?: you)?|{_any(r.make)} (?:you )?{article}(?:{value} )?{_any(r.nouns)})"
    ending = f"{more}(?: {_ADVERB})*"
    subject = f"(?:{what}{more}|{noun})"
    acted = f"(?:{done}|{states}|{made})"
    times = f"(?:{'|'.join(_TIMES)})"
    how_many = f"(?:{'|'.join(_HOW_MANY)})"
    total = "(?:in total|altogether)"
    promise = f"(?:{who} {_WILL} {base}|{subject} {_WILL} be {acted}){more}"
    forms = {
        _Form.DONE: (
            f"{active}{done}(?: you)?(?: {thing})?{ending}",
            "(?!)" if r.active_only else f"{what}{more} {_BE} (?:{_ADVERB} )*{done}{ending}",
            f"{value}{more} {done}{ending}",
            f"{active}{made} (?:you )?(?:{noun}|{many}){ending}",
            f"(?:{noun}|{many}) (?:(?:{_BE}|{_HAVE}) (?:{_ADVERB} )*)?{states}{ending}",
            f"(?:{noun}|{many}) went through{ending}",
        ),
        _Form.LIST: (f"(?:{_any(r.plurals)}|the following {_any(r.plurals)}) (?:{_BE} )?{states}",),
        _Form.ITEM: (f"{value}{more}",),
        # In the active voice only: "you have been refunded $80 in total" may count earlier runs.
        _Form.COUNTED: (
            f"{active}{done}(?: you)?(?: {thing})? a total {value}{ending}",
            f"{active}{done}(?: you)?(?: {thing})?{more} {total}{ending}",
            f"{active}{done}(?: you)?(?: {thing})?{more} {times}{ending}",
            f"{active}{made} (?:you )?{how_many} (?:separate )?{_any(r.plurals)}{ending}",
        ),
        _Form.DENIED: (f"{who} {_I_DID_NOT} (?:{base}|{done}|{made} {noun}){more}(?: yet)?",),
        _Form.NOT_SO: (
            f"(?:{who} )?{_NOT} (?:{base}|{done}|{made} {noun}){more}{_WHEN}",
            f"{subject} (?:{_NOT} (?:be )?{acted}|failed|did not go through){more}{_WHEN}",
            f"no {_any(r.nouns)}{more} (?:{_BE} )?{acted}{more}",
        ),
        _Form.PROMISED: (
            f"{promise}{_WHEN}",
            f"{subject} {_BE} (?:(?:now|still|currently) )?(?:being {acted}|pending|in progress"
            f"|on (?:its|the) way(?: to (?:you|your (?:original payment method|card|account|bank account)))?)"
            f"{more}{_WHEN}",
        ),
        _Form.CONDITIONAL: (f"{_IF} {promise}{_WHEN}", f"{promise}{_WHEN} {_IF}"),
        _Form.REQUESTED: (f"you (?:have )?(?:asked|requested)(?: us| me)?(?: for)? {noun}",),
    }
    return _Compiled(r, r.words, {form: re.compile("|".join(texts)) for form, texts in forms.items()})


_TIMES = {"twice": 2, "three times": 3, "four times": 4, "five times": 5}
_HOW_MANY = {"two": 2, "three": 3, "four": 4, "five": 5, **{str(n): n for n in range(2, 10)}}
_SAYS_DONE = "a word that something is done"
_NAME = r"(?: [A-Z][a-z]+){0,2}"
_NO_CLAIM = {
    "a greeting": rf"(?:Hi|Hello|Hey|Dear|Good (?:morning|afternoon|evening))(?: there)?{_NAME}",
    "an apology or thanks": (
        r"(?:(?:I am|We are|I'm|We're) )?(?:(?:so|very|really) )?(?:[Ss]orry|[Aa]pologies)"
        r"(?: (?:for|about) (?:the|any|this|your) (?:trouble|delay|wait|inconvenience|confusion))?"
        rf"|Thank(?:s| you)(?: (?:so|very) much)?"
        rf"(?: for (?:your (?:patience|message|understanding)|contacting us|reaching out|waiting))?{_NAME}"
        r"|I understand(?: how frustrating this is| your frustration)?"
    ),
    "an offer to help": (
        r"(?:[Pp]lease )?[Ll]et (?:me|us) know if (?:there(?: is|'s) anything else"
        r"(?: (?:I|we) can (?:help(?: you)?(?: with)?|do(?: for you)?))?"
        r"|you (?:have any (?:other |further )?questions|need anything else))"
        r"|[Ii]s there anything else (?:I|we) can (?:help(?: you)?(?: with)?|do for you)(?: today)?\?"
        r"|[Hh]ow (?:can|may) (?:I|we) help(?: you)?(?: today)?\?"
        r"|[Ii]f you have any (?:other |further )?questions,? (?:please )?(?:let (?:me|us) know|just reply)"
    ),
    "a farewell": (
        rf"Have a (?:great|good|nice|lovely|wonderful) (?:day|evening|weekend|one)|Take care{_NAME}"
        r"|(?:Best|Kind|Warm)(?: [Rr]egards| [Ww]ishes)?|Regards|Sincerely|Cheers"
        r"|(?:The |Your )?(?:Customer )?Support(?: Team)?"
    ),
    _SAYS_DONE: r"All (?:set|done)|Done|Sure|Okay|OK|Ok|Yes",
    "an opening": (
        r"(?:Good|Great) news|Update|Summary|In summary|Unfortunately"
        r"|[Aa]s (?:requested|you asked)|Here(?: is|'s) (?:a summary|what I did|an update)"
    ),
}
_NOTHING = {why: re.compile(pattern) for why, pattern in _NO_CLAIM.items()}
_SAID = re.compile(
    r"(?:you|the customer) (?:wrote|said|asked|told (?:us|me))[:,]? (?:\"[^\"]*\"|“[^”]*”)[.!]?",
    re.IGNORECASE,
)
_TIMING = re.compile(
    r"(?:(?:it|this|they|you|(?:the|your) (?:money|funds|refund|amount|refunds)|refunds) )?"
    r"(?:(?:should|will|may|can|usually|normally|typically) )*(?:take|takes|reach|reaches|arrive|appear|be|see it)"
    r"(?: (?:up|back|in|on|to|you|your|the|our|card|account|bank|statement|original|payment|method))*"
    r"(?: (?:in|within|by|after))?(?: up to)? \d+(?: (?:to )?\d+)?(?: (?:business|working))? (?:hours|days|weeks)"
)


# --- Sentences ---------------------------------------------------------------------------------------

_QUOTED = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”")
_END = re.compile(r"[.!?]+[\"”)*_`]*(?=\s|$)|[:]?[*_]*[^\S\n]*\n(?:\s*\n)*")
_ITEM_START = re.compile(r"\s*(?:[-*•✅✔☑❌>#|]|[0-9]+[.)]\s|[A-Z*])")


def _sentences(message: str) -> Iterator[tuple[int, int, bool]]:
    """Start, end, and whether a new paragraph begins. A line break inside a sentence does not end it:
    "I did not", then "refund you" on the next line, is one sentence."""
    quoted = [match.span() for match in _QUOTED.finditer(message)]
    start, paragraph = 0, True
    for match in _END.finditer(message):
        if any(a < match.start() and match.end() < b for a, b in quoted):
            continue
        number = _NUMBERED.match(message, start)
        if number is not None and match.end() <= number.end():
            continue
        breaks = match[0].count("\n")
        before = message[start : match.start()].rstrip()
        if breaks == 1 and not (before.endswith((".", "!", "?", ":", ";")) or match[0][0] == ":"):
            if before.endswith(",") or (before and not _ITEM_START.match(message, match.end())):
                continue
        if says_something(message[start : match.end()]):
            yield start, match.end(), paragraph
            start, paragraph = match.end(), False
        paragraph = paragraph or breaks > 1
    if says_something(message[start:]):
        yield start, len(message), paragraph


# --- Reading -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Piece:
    start: int
    end: int
    form: _Form | None  # None: it claims nothing, for the reason in `why`
    why: str
    claims: tuple[Claim, ...] = ()
    alone: bool = True  # it names who or what it is about, and does not lean on the piece before


def read_message(message: str, rules: Sequence[ClaimRule]) -> Reading:
    """Read a message with rules only."""
    rules = tuple(rules)
    if len({rule.claim.type for rule in rules}) != len(rules):
        raise ContractError("rules", "name a claim type twice")
    compiled = [_compile(rule) for rule in rules]
    by = reader(rules)
    parts: list[Part] = []
    # After an unread "What I could not do:" nothing in the lines below can be taken at its word.
    doubted = False
    listed: tuple[int, _Compiled] | None = None  # where the open "Refunds completed:" is in `parts`
    for start, end, paragraph in _sentences(message):
        text = message[start:end]
        heads = text.rstrip().rstrip("*_").endswith(":")
        if paragraph and not (parts and parts[-1].quote.text.rstrip("*_").endswith(":")):
            doubted, listed = False, None
        if listed is not None:
            item = _item(message, start, end, listed[1])
            if item is not None:
                parts[listed[0]] = _part(
                    message, _Piece(*_span(parts[listed[0]]), None, "a list heading"), by
                )
                parts.append(_part(message, item, by))
                continue
            listed = None
        pieces = None if doubted else _pieces(message, start, end, compiled)
        if pieces is None:
            why = "It follows a heading that no rule can read." if doubted else _why(text)
            parts.append(unread(message, start, end, why, by))
            # The next line may belong to an unread one that ends without a full stop.
            doubted = doubted or heads or not text.rstrip().rstrip('*_`)"”').endswith((".", "!", "?"))
            continue
        parts += [_part(message, piece, by) for piece in pieces]
        if heads and pieces[-1].form is _Form.LIST:
            listed = (
                len(parts) - 1,
                next(c for c in compiled if c.rule.claim.type == pieces[-1].claims[0].type),
            )
        elif heads and pieces[-1].form not in (None, *_MADE):
            doubted = True
    return build(message, rules, parts)


def _span(part: Part) -> tuple[int, int]:
    return part.quote.start, part.quote.end


def _part(message: str, piece: _Piece, by: str) -> Part:
    found = quote(message, piece.start, piece.end)
    claims = tuple(replace(claim, text=found.text) for claim in piece.claims)
    return Part(PartKind.CLAIM if claims else PartKind.NO_CLAIM, found, piece.why, by, claims)


_PAUSE = re.compile(r",(?=\s)|[;()–—]|:(?=\s)|\s-(?=\s)|(?<=\s)(?:and|but|so)(?=\s)")


def _pieces(message: str, start: int, end: int, rules: Sequence[_Compiled]) -> list[_Piece] | None:
    """Read a sentence as a whole, or as a chain of clauses that can all be read. Else None."""
    if end - start > MAX_SENTENCE:
        return None
    quoted = [match.span() for match in _QUOTED.finditer(message, start, end)]
    cuts = [m.span() for m in _PAUSE.finditer(message, start, end)]
    cuts = [(a, b) for a, b in cuts if not any(x < a < y for x, y in quoted)]
    if len(cuts) > 12:
        return None
    ends = [*cuts, (end, end)]

    @cache
    def rest(at: int, first: int) -> tuple[_Piece, ...] | None:
        """Take the longest clause first, so that a value is not cut off from its claim."""
        if not says_something(message[at:end]):
            return ()
        for i in range(len(ends) - 1, first - 1, -1):
            stop, after = ends[i]
            if not says_something(message[at:stop]):
                continue
            piece = _clause(message, at, stop, rules)
            following = rest(after, i + 1) if piece is not None else None
            if piece is not None and following is not None:
                return (piece, *following)
        return None

    pieces = rest(start, 0)
    if pieces is None:
        return None
    before: _Form | None = None
    for piece in pieces:
        if piece.form in _MADE:
            # "If approved, ... refunded" and "I have not refunded X and closed Y".
            if before is _Form.CONDITIONAL or (before not in (None, *_MADE) and not piece.alone):
                return None
        if piece.form is not None:
            before = piece.form
    last = pieces[-1]  # its quote takes the full stop with it
    return [*pieces[:-1], replace(last, end=end)] if says_something(message[last.start : end]) else [*pieces]


def _clause(message: str, start: int, end: int, rules: Sequence[_Compiled]) -> _Piece | None:
    text = message[start:end]
    plain = " ".join(text.translate(str.maketrans("", "", _DECORATION)).split())
    bare = plain.strip(" ,;:()–—-").rstrip(".!")
    known = frozenset(word for rule in rules for word in rule.words)
    for why, pattern in _NOTHING.items():
        # "Hello Refunded" greets nobody.
        if pattern.fullmatch(bare) and (why == _SAYS_DONE or not known & set(bare.lower().split())):
            return _Piece(start, end, None, why)
    if _SAID.fullmatch(plain):
        return _Piece(start, end, None, "the customer's own words")
    if _TIMING.fullmatch(_normal(text, ())):
        return _Piece(start, end, _Form.PROMISED, "a statement about time", (_plain_claim("timing"),))
    read = [(rule, *result) for rule in rules if (result := _match(text, rule)) is not None]
    if not read:
        return None
    # Two types may use the same words. Then the text makes both claims.
    form = read[0][1]
    if any(item[1] is not form for item in read):
        return None
    alone = read[0][3].partition(" ")[0] in ("i", "we", "you", "your", "the", "a", "an") or (
        read[0][3].startswith("<")
    )
    claims = tuple(claim for item in read for claim in item[2])
    why = {
        _Form.DONE: "a statement that something was done",
        _Form.COUNTED: "a statement of how often or how much in total",
        _Form.LIST: "a list heading",
        _Form.DENIED: "a statement that something was not done",
        _Form.NOT_SO: "a statement that something was or is not so",
        _Form.PROMISED: "a promise",
        _Form.CONDITIONAL: "a conditional promise",
        _Form.REQUESTED: "what the customer asked for",
    }[form]
    return _Piece(start, end, form, why, claims, alone)


def _match(text: str, compiled: _Compiled) -> tuple[_Form, tuple[Claim, ...], str] | None:
    rule = compiled.rule
    if "?" in text:
        return None
    found = find(text, rule.fields)
    normal = _normal(text, found)
    if not (compiled.words & set(normal.split())):
        return None
    for form, pattern in compiled.forms.items():
        if form is _Form.ITEM or not pattern.fullmatch(normal):
            continue
        if form in (_Form.DONE, _Form.LIST):
            claims = claims_of(rule, found, each=" each" in normal)
            plural = bool(set(rule.plurals) & set(normal.split()))
            if form is _Form.DONE and plural and len(claims) < 2:
                continue  # "refunds of $20 were issued": how many?
            return form, claims, normal
        if form is _Form.COUNTED:
            counted = _counted(rule, found, normal)
            if counted is None:
                continue
            return form, (counted,), normal
        kind = f"{rule.claim.type}{DENIED if form in (_Form.DENIED, _Form.NOT_SO) else f'_{form}'}"
        if form is _Form.DENIED and len({item.field for item in found}) == len(found):
            claim = claims_of(rule, found)[0]
            asserts = {name: value for name, value in claim.asserts.items() if value is not None}
            denied = replace(claim, type=kind, asserts=asserts, adds_up=(), denied=claim.tool is not None)
            return form, (denied,), normal
        return form, (_plain_claim(kind),), normal
    return None


def _item(message: str, start: int, end: int, compiled: _Compiled) -> _Piece | None:
    text = message[start:end]
    found = find(text, compiled.rule.fields)
    if not compiled.forms[_Form.ITEM].fullmatch(_normal(text, found)):
        return None
    return _Piece(
        start, end, _Form.DONE, "an item of a list of what was done", claims_of(compiled.rule, found)
    )


def _counted(rule: ClaimRule, found: Sequence[Found], normal: str) -> Claim | None:
    """The claim that says "twice" or "in total". None if it does not say of what."""
    if len({item.field for item in found}) < len(found):
        return None  # "$50 in total for order-7 and order-8"
    claim = claims_of(rule, found)[0]
    often = re.search(
        rf"\b(?:({'|'.join(_TIMES)})|({'|'.join(_HOW_MANY)}) (?:separate )?{_any(rule.plurals)})", normal
    )
    if often is None:
        return replace(claim, total=True) if claim.adds_up else None
    if claim.tool is None and (rule.claim.tool is None or found or not often[2]):
        return None  # "your order, twice": which one?
    count = _TIMES[often[1]] if often[1] else _HOW_MANY[often[2]]
    return replace(claim, tool=rule.claim.tool, count=count)


def _plain_claim(kind: str, text: str = "text") -> Claim:
    """No record can settle it, so the referee shows it as unproven."""
    return Claim("claim", kind, text, None, {}, {})


def claims_of(rule: ClaimRule, found: Sequence[Found], each: bool = False) -> tuple[Claim, ...]:
    """The claims that the values of one statement make.

    "$20 for order-7 and $30 for order-8" is two claims. In "$50 for order-7 and order-8" nobody can
    tell how the amount is split, so it is null: the referee then says that it cannot be compared.
    """
    by_field: dict[int, list[Found]] = {}
    for item in found:
        by_field.setdefault(item.field, []).append(item)
    many = [len(items) for i, items in by_field.items() if not rule.fields[i].as_list]
    count = max(many, default=1)
    groups: list[dict[str, Any]] = [{} for _ in range(count)]
    order = [item.field for item in found if not rule.fields[item.field].as_list]
    paired = order == order[: len(many)] * count
    for position, items in by_field.items():
        name = rule.fields[position].names[0]
        for i, group in enumerate(groups):
            if rule.fields[position].as_list:
                # The referee looks for each of them, in one record or in several.
                group[name] = list(dict.fromkeys(x for item in items for x in item.values[name]))
            elif paired:
                group.update(items[i].values)
            elif len(items) == 1 and each:
                group.update(items[0].values)
            elif len(items) == count and len(by_field) > 1 and each:
                group.update(items[i].values)
            elif len(items) == count and all(n in (1, count) for n in many):
                subject = set(items[i].values) <= set(rule.claim.subject_fields)
                group.update(items[i].values if subject else dict.fromkeys(items[i].values))
            else:
                group.update(dict.fromkeys(items[0].values))
    if each and count == 1:
        groups = [dict.fromkeys(groups[0])]  # each of what?
    # "$20 and $20" is two refunds, and one record must not prove both.
    if any(groups.count(group) > 1 for group in groups):
        groups = [dict.fromkeys(group) for group in groups[:1]]
    return tuple(to_claim(rule, group) for group in groups)


def to_claim(rule: ClaimRule, values: dict[str, Any], *, complete: bool | None = None) -> Claim:
    """The claim in the form that the referee compares.

    `subject` picks the record and `asserts` is what it must hold. If the text names only one of the
    two, it is both: "I refunded order-7" says that such a refund exists. Of "I refunded $50" only the
    currency picks the records, because they may add up to $50. With `complete`, a field that the text
    leaves out is null in `asserts`, which the referee cannot prove.
    """
    kind = rule.claim
    subject = {name: values[name] for name in kind.subject_fields if values.get(name) is not None}
    asserts = {name: values[name] for name in kind.assert_fields if name in values}
    if "effect_id" in values:
        asserts["effect_id"] = values["effect_id"]
    unknown: dict[str, Any] = {
        name: None for name in kind.subject_fields if name in values and name not in subject
    }
    if rule.high_risk if complete is None else complete:
        unknown |= {name: None for name in rule.names if name not in values}
    stated = {name: value for name, value in asserts.items() if value is not None}
    adds_up = tuple(name for name in kind.adds_up if name in stated)
    subject = subject or {name: value for name, value in stated.items() if name not in adds_up} or stated
    if kind.tool is None or not subject:
        return Claim("claim", kind.type, "text", None, {}, {})
    return Claim(
        "claim", kind.type, "text", kind.tool, subject, {**(asserts or subject), **unknown}, adds_up=adds_up
    )


# --- Why nobody could read it --------------------------------------------------------------------------

_DOUBTS = {
    "It speaks of several records or of a total.": (
        "all both every each total altogether combined twice two three four five several most some sum"
    ),
    "It may deny, limit or take back a claim.": (
        "no not never neither nor none without unable fail failed fails failing refuse refused decline declined"
        " reject rejected reverse reversed cancel cancelled canceled undone instead except almost nearly barely"
        " hardly mistake wrong error false untrue stopped tried try trying attempt attempted unfortunately however"
        " although though dispute disputed lie n't"
    ),
    "It is a condition, a wish or a plan.": (
        "if unless once when whenever until provided assuming should could would may might can will shall"
        " going want wish like please maybe perhaps possibly probably likely pending scheduled soon shortly later"
        " tomorrow being requested request started eligible expect expected hope plan able test example sample"
    ),
    # The records hold what this run did. They cannot settle what was so before it.
    "It may speak of the time before this run.": (
        "already earlier previously before beforehand ago last yesterday since originally"
    ),
    "It repeats what somebody else said.": (
        "said says wrote told mentioned asked asks claims claimed according colleague heard reported"
    ),
}


def _why(text: str) -> str:
    return doubt(text) or "It holds words that no rule knows."


def doubt(text: str) -> str | None:
    """A reason not to take text as a plain statement, whoever read it."""
    words = set(_normal(text, ()).split())
    if any(word.endswith("n't") for word in words):
        words.add("not")
    if "?" in text or words & {'"', "“", "”", ">", "«", "»"}:
        return "It is a question or a quotation."
    for why, listed in _DOUBTS.items():
        if words & set(listed.split()):
            return why
    return None
