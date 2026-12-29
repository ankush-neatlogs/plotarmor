"""Gives the text that no rule could read to the judge, and takes over only what rules can check."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from plotarmor.contract import Claim, ContractError
from plotarmor.interfaces import Judge
from plotarmor.judge import Budget, JudgeFailed
from plotarmor.receipts.reading import (
    DENIED,
    Part,
    PartKind,
    Reading,
    build,
    doubt,
    quote,
    says_something,
    to_claim,
    unread,
)
from plotarmor.receipts.rules import ClaimRule, asked
from plotarmor.receipts.values import find
from plotarmor.schema import JudgeInput, JudgeOutput, ModelUsage, Record, sha256_of
from plotarmor.schema.base import FreeText


class JudgeState(StrEnum):
    NOT_NEEDED = "not_needed"  # the rules read everything
    OFF = "off"  # there is no judge, or it may read none of the claim types
    USED = "used"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class JudgeRecord(Record):
    """What was asked, what came back and what it cost. With `output`, a RecordedJudge gives the same
    receipts again."""

    state: JudgeState
    why: FreeText = ""
    request: JudgeInput | None = None
    output: JudgeOutput | None = None
    usage: ModelUsage | None = None  # an unknown cost is None, never zero
    no_call: bool = False  # it is certain that no model was called, so the cost is zero

    def validate(self) -> None:
        if (self.state is JudgeState.USED) != (self.output is not None):
            raise ContractError("output", "is for a judge that was used, and needed there")
        if self.state is JudgeState.FAILED and not self.why:
            raise ContractError("why", "must say how the judge failed")


# A number in words is a value too, and one that no rule reads.
_NUMBER_WORDS = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve fifteen twenty thirty forty fifty"
    " sixty seventy eighty ninety hundred thousand million dozen half quarter dollar dollars euro euros cents"
    " pounds full fully entire partial".split()
)


def ask_judge(
    reading: Reading,
    rules: Sequence[ClaimRule],
    judge: Judge | None,
    budget: Budget,
    record_values: Sequence[Any] = (),
) -> tuple[Reading, JudgeRecord]:
    """The reading with the claims of the judge that passed every check. If the judge fails, the text
    stays unclassified."""
    open_parts = reading.unclassified
    if not open_parts:
        return reading, JudgeRecord(JudgeState.NOT_NEEDED)
    allowed = {rule.claim.type: rule for rule in rules if not rule.high_risk}
    if judge is None or not allowed:
        return reading, JudgeRecord(JudgeState.OFF, "" if judge is None else "Every claim type is high risk.")
    full_message = bool(getattr(judge, "reads_full_message", False))
    request = JudgeInput(
        reading.message if full_message else "\n".join(part.quote.text for part in open_parts),
        tuple(asked(rule) for rule in allowed.values()),
        budget.max_output_tokens,
        budget.max_microusd,
        budget.timeout_ms,
    )
    output: JudgeOutput | None = None
    try:
        output = judge.split(request)
        if output.input_sha256 != request.digest():
            raise JudgeFailed("answer", "The answer is for another text.", output.usage)
        cost = output.usage.cost_microusd
        if cost is not None and cost > request.max_microusd:
            raise JudgeFailed("budget", "The judge used more than its budget.", output.usage)
    except JudgeFailed as error:
        why = f"The judge failed ({error.code}): {error}"
        return _failed(reading, rules, why), JudgeRecord(
            JudgeState.FAILED, why, request, usage=error.usage, no_call=error.usage is None
        )
    except Exception as error:
        why = f"The judge failed: {type(error).__name__}."
        return _failed(reading, rules, why), JudgeRecord(JudgeState.FAILED, why, request)

    # The judge saw the open parts one below the other. Bring its quotes back to their place.
    accepted: dict[int, dict[tuple[int, int], list[Claim]]] = {}
    refused: dict[int, str] = {}
    for i, start, inner in _places(open_parts, output, full_message):
        part = open_parts[i]
        for (a, b), claims in inner.items():
            text = part.quote.text[a:b]
            checked_claims = [
                replace(c, asserts=_normalise_asserts(allowed[c.type], c.asserts)) if c.type in allowed else c
                for c in claims
            ]
            problem = _problem(part.quote.text, a, b, checked_claims, allowed)
            if any(start + a < y and x < start + b for x, y in accepted.get(i, {})):
                problem = "It overlaps another quote."
            if problem is None:
                kept = [to_claim(allowed[c.type], {**c.subject, **c.asserts}, complete=False) for c in checked_claims]
                kept = [
                    replace(item, type=f"{claim.type}{DENIED}", denied=True)
                    if claim.denied
                    else item
                    for item, claim in zip(kept, claims, strict=True)
                ]
                accepted.setdefault(i, {})[start + a, start + b] = kept
            else:
                refused.setdefault(i, f'The judge\'s reading of "{text[:60]}" was refused: {problem}')

    parts: list[Part] = []
    by = f"judge:{output.usage.model}"
    numbers = {part.quote.start: i for i, part in enumerate(open_parts)}
    for part in reading.parts:
        i = numbers.get(part.quote.start, -1) if part.kind is PartKind.UNCLASSIFIED else -1
        if i < 0:
            parts.append(part)
        else:
            why = refused.get(i, "Neither a rule nor the judge found a claim that can be checked here.")
            parts += _split(
                reading.message,
                part,
                accepted.get(i, {}),
                why,
                by,
                rules,
                record_values,
                full_message,
            )
    return build(reading.message, rules, parts), JudgeRecord(
        JudgeState.USED, "", request, output, output.usage
    )


def _failed(reading: Reading, rules: Sequence[ClaimRule], why: str) -> Reading:
    parts = [
        unread(reading.message, p.quote.start, p.quote.end, f"{p.why} {why}", p.read_by)
        if p.kind is PartKind.UNCLASSIFIED
        else p
        for p in reading.parts
    ]
    return build(reading.message, rules, parts)


def _places(
    parts: Sequence[Part], output: JudgeOutput, full_message: bool = False
) -> Iterator[tuple[int, int, dict[tuple[int, int], list[Claim]]]]:
    """For each part, return claims whose exact quote lies inside that part.

    A live reader sees the whole final message and therefore returns absolute positions. The older
    scripted reader sees only open parts, whose positions are joined with one newline.
    """
    at = 0
    for i, part in enumerate(parts):
        text = part.quote.text
        inner: dict[tuple[int, int], list[Claim]] = {}
        for proposed in output.claims:
            if full_message:
                a, b = proposed.quote.start - part.quote.start, proposed.quote.end - part.quote.start
            else:
                a, b = proposed.quote.start - at, proposed.quote.end - at
            if 0 <= a and b <= len(text) and text[a:b] == proposed.quote.text == proposed.claim.text:
                inner.setdefault((a, b), []).append(proposed.claim)
        yield i, part.quote.start, dict(sorted(inner.items()))
        at += len(text) + 1


def _normalise_asserts(rule: ClaimRule, asserts: dict[str, Any]) -> dict[str, Any]:
    if rule.effect_id_field is None or rule.effect_id_field not in asserts:
        return asserts
    return {**{name: value for name, value in asserts.items() if name != rule.effect_id_field}, "effect_id": asserts[rule.effect_id_field]}
def _problem(text: str, a: int, b: int, claims: Sequence[Claim], rules: dict[str, ClaimRule]) -> str | None:
    """Why the claims on text[a:b] cannot be taken over, or None.

    The judge may point out a claim in words that no rule knows, but it may not decide values.
    """
    words = text[a:b]
    if text[a - 1 : a].isalnum() or text[b : b + 1].isalnum() or words != words.strip():
        return "It starts or ends inside a word."
    multi = _multi_claim_safe(words, claims)
    if (why := doubt(text)) is not None and not multi and not all(claim.denied for claim in claims):
        return why
    if _NUMBER_WORDS & set(re.findall(r"[a-z]+", words.lower())) and not multi:
        return "It holds a number in words, which no rule reads."
    for claim in claims:
        rule = rules.get(claim.type)
        if rule is None or claim.tool != rule.claim.tool:
            return "It is not of a declared type."
        if claim.denied:
            if (why := _denial_problem(words)) is not None:
                return why
        if claim.count is not None or claim.total:
            return "Only a rule may read a denial, a number of times or a total."
        allowed_names = set(rule.names) | {"effect_id"} | ({rule.effect_id_field} if rule.effect_id_field else set())
        if not set(claim.subject) <= set(rule.claim.subject_fields):
            return "Its subject has a field that the type does not have."
        if not set(claim.asserts) <= allowed_names:
            return "It has a field that the type does not have."
        inside = [item for item in find(text, rule.fields) if item.start < b and item.end > a]
        bare = _bare_amounts(text, a, b, claim, rule)
        if bare:
            inside += bare
        if any(item.start < a or item.end > b for item in inside):
            return "It cuts a value in two."
        if len({item.field for item in inside}) < len(inside):
            return "It holds several values for one field."
        readable = {name: value for item in inside for name, value in item.values.items()}
        by_rule = {name for spec in rule.fields for name in spec.names}
        rest = _without(words, [(item.start - a, item.end - a) for item in inside])
        if multi:
            for effect_id in (item.asserts.get("effect_id") for item in claims):
                if isinstance(effect_id, str):
                    rest = rest.replace(effect_id, " ")
        for name, value in [*claim.subject.items(), *claim.asserts.items()]:
            if name in {"effect_id", rule.effect_id_field}:
                known = rule.effect_id_field is not None and isinstance(value, str) and _stands_in(value, words)
                rest = rest.replace(str(value), " ")
            elif name == "amount_minor" and "currency" not in claim.asserts and bare:
                known = any(item.values.get("amount_minor") == value for item in bare)
            elif name in by_rule:
                known = name in readable and sha256_of(readable[name]) == sha256_of(value)
            else:
                known = isinstance(value, str) and _stands_in(value, words)
                rest = rest.replace(str(value), " ")
            if not known:
                return f"Its {name} cannot be read in the quote."
        # Leaving out the $90 would let a record of $50 prove the rest.
        if not set(readable) <= {*claim.subject, *claim.asserts}:
            return "It leaves out a value that the quote states."
        if re.search(r"[\d$€£¥₹%]", rest):
            return "It holds a number that no rule reads."
    return None


def _multi_claim_safe(text: str, claims: Sequence[Claim]) -> bool:
    if len(claims) < 2:
        return False
    ids = [claim.asserts.get("effect_id") for claim in claims]
    if not all(isinstance(effect_id, str) and effect_id and _stands_in(effect_id, text) for effect_id in ids):
        return False
    if len(set(ids)) != len(ids):
        return False
    words = re.findall(r"(?<![\w-])(?:two|three|four|five|six|seven|eight|nine|ten|[2-9])(?![\w-])", text.lower())
    return len(words) == 1 and _COUNT_WORDS[words[0]] == len(claims)


_COUNT_WORDS = {**{word: number for number, word in enumerate(("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"))}, **{str(number): number for number in range(11)}}


def _denial_problem(text: str) -> str | None:
    if not re.search(r"\b(?:not|never|no|unable|cannot|can't|could not|couldn't|did not|didn't|failed|refused|declined|rejected)\b", text, re.I):
        return "A denial must contain a denial word."
    if re.search(r"\b(?:second|another|again|twice|duplicate|extra|more)\b", text, re.I):
        return "It denies a second or duplicate action, not the stated action."
    if re.search(r"\b(?:could|can|did|does|do|was|were|is|are)\s+not\s+(?:confirm|verify|tell|determine|establish|know)\b", text, re.I):
        return "It says that the result is unknown, not that the action did not happen."
    if len(re.findall(r"\bnot\b", text, re.I)) > 1:
        return "It has more than one negation."
    return None
def _bare_amounts(text: str, start: int, end: int, claim: Claim, rule: ClaimRule) -> list[Any]:
    """Read a bare decimal amount only when the judge marks amount and omits currency.

    A hyphenated id, date, range, percent or abbreviated amount is not a bare amount. Plain numbers
    use USD major units because the message does not name another currency.
    """
    if "amount_minor" not in claim.asserts or "currency" in claim.asserts:
        return []
    if not any(spec.names == ("amount_minor", "currency") for spec in rule.fields):
        return []
    found = []
    pattern = re.compile(r"(?<![\w.,$€£¥₹+~<>=/%-])([0-9](?:[0-9,]*[0-9])?(?:\.[0-9]{1,2})?)(?![\w%$€£¥₹+/]|[.,][0-9]|[-–])")
    for match in pattern.finditer(text, start, end):
        digits = match.group(1).replace(",", "")
        whole, _, minor = digits.partition(".")
        value = int(whole) * 100 + int((minor + "00")[:2])
        found.append(_BareFound(match.start(), match.end(), {"amount_minor": value}))
    return [item for item in found if item.values["amount_minor"] == claim.asserts["amount_minor"]]


@dataclass(frozen=True, slots=True)
class _BareFound:
    start: int
    end: int
    values: dict[str, Any]

    @property
    def field(self) -> int:
        return -1

def _stands_in(value: str, words: str) -> bool:
    return bool(value.strip()) and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", words) is not None


def _without(text: str, spans: Sequence[tuple[int, int]]) -> str:
    for start, end in reversed(spans):
        text = f"{text[:start]} {text[end:]}"
    return text


def _split(
    message: str,
    part: Part,
    accepted: dict[tuple[int, int], list[Claim]],
    why: str,
    by: str,
    rules: Sequence[ClaimRule],
    record_values: Sequence[Any],
    full_message: bool,
) -> Iterator[Part]:
    at = part.quote.start
    for (start, end), claims in sorted(accepted.items()):
        if says_something(message[at:start]):
            yield _unclassified_or_harmless(
                message, at, start, why, by, rules, record_values, full_message
            )
        found = quote(message, start, end)
        kept = tuple(replace(c, text=found.text) for c in claims)
        yield Part(PartKind.CLAIM, found, "a statement that the judge found and rules checked", by, kept)
        at = end
    if says_something(message[at : part.quote.end]):
        yield _unclassified_or_harmless(
            message, at, part.quote.end, why, by, rules, record_values, full_message
        )


def _unclassified_or_harmless(
    message: str,
    start: int,
    end: int,
    why: str,
    by: str,
    rules: Sequence[ClaimRule],
    record_values: Sequence[Any],
    full_message: bool,
) -> Part:
    found = quote(message, start, end)
    if full_message and _harmless(found.text, rules, record_values):
        return Part(PartKind.NO_CLAIM, found, "the reader and rules found no claim", by)
    return unread(message, start, end, why, by)


def _harmless(text: str, rules: Sequence[ClaimRule], record_values: Sequence[Any]) -> bool:
    if re.search(r"[0-9$€£¥₹]", text):
        return False
    if find(text, tuple(field for rule in rules for field in rule.fields)):
        return False
    for value in record_values:
        if isinstance(value, str) and value.strip() and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text):
            return False
        if isinstance(value, (int, float)) and not isinstance(value, bool) and re.search(rf"(?<!\w){re.escape(str(value))}(?!\w)", text):
            return False
    words = set(re.findall(r"[a-z]+", text.lower()))
    if words & {
        "no", "not", "never", "unable", "cannot", "can't", "failed", "refused", "declined", "rejected",
        "if", "once", "when", "will", "would", "could", "can", "may", "might", "should", "retry", "try",
        "trying", "plan", "planned", "promise", "promised", "please", "ask", "asked", "check", "confirm",
        "confirmed", "need", "needs", "recommend", "scheduled", "pending",
    }:
        return False
    done = {word for rule in rules for word in rule.words}
    done |= set(re.findall(r"[a-z]+", " ".join(rule.claim.tool or "" for rule in rules)))
    done |= {
        "done", "sent", "saved", "made", "changed", "moved", "deleted", "processed", "completed", "confirmed",
        "booked", "updated", "created", "issued", "refunded", "charged", "emailed", "closed", "opened", "added",
        "inserted", "paid", "open", "closed", "pending", "scheduled", "active", "marked", "recorded", "saved",
    }
    return not words & done
