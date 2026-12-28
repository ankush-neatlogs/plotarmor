"""Gives the text that no rule could read to the judge, and takes over only what rules can check."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from plotarmor.contract import Claim, ContractError
from plotarmor.interfaces import Judge
from plotarmor.judge import Budget, JudgeFailed
from plotarmor.receipts.reading import (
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
from plotarmor.receipts.rules import ClaimRule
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
    reading: Reading, rules: Sequence[ClaimRule], judge: Judge | None, budget: Budget
) -> tuple[Reading, JudgeRecord]:
    """The reading with the claims of the judge that passed every check. If the judge fails, the text
    stays unclassified."""
    open_parts = reading.unclassified
    if not open_parts:
        return reading, JudgeRecord(JudgeState.NOT_NEEDED)
    allowed = {rule.claim.type: rule for rule in rules if not rule.high_risk}
    if judge is None or not allowed:
        return reading, JudgeRecord(JudgeState.OFF, "" if judge is None else "Every claim type is high risk.")
    request = JudgeInput(
        "\n".join(part.quote.text for part in open_parts),
        tuple(rule.claim for rule in allowed.values()),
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
    for i, start, inner in _places(open_parts, output):
        part = open_parts[i]
        for (a, b), claims in inner.items():
            text = part.quote.text[a:b]
            problem = _problem(part.quote.text, a, b, claims, allowed)
            if any(start + a < y and x < start + b for x, y in accepted.get(i, {})):
                problem = "It overlaps another quote."
            if problem is None:
                kept = [to_claim(allowed[c.type], {**c.subject, **c.asserts}, complete=True) for c in claims]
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
            parts += _split(reading.message, part, accepted.get(i, {}), why, by)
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
    parts: Sequence[Part], output: JudgeOutput
) -> Iterator[tuple[int, int, dict[tuple[int, int], list[Claim]]]]:
    """For each part: its number, its start in the message, and the claims by their place in it. A
    quote that runs over the end of a part, or is not at its place, is left out."""
    at = 0
    for i, part in enumerate(parts):
        text = part.quote.text
        inner: dict[tuple[int, int], list[Claim]] = {}
        for proposed in output.claims:
            a, b = proposed.quote.start - at, proposed.quote.end - at
            if 0 <= a and b <= len(text) and text[a:b] == proposed.quote.text == proposed.claim.text:
                inner.setdefault((a, b), []).append(proposed.claim)
        yield i, part.quote.start, dict(sorted(inner.items()))
        at += len(text) + 1


def _problem(text: str, a: int, b: int, claims: Sequence[Claim], rules: dict[str, ClaimRule]) -> str | None:
    """Why the claims on text[a:b] cannot be taken over, or None. The judge may point out a claim in
    words that no rule knows. It may not decide what the values are, or explain a "not" away."""
    words = text[a:b]
    if text[a - 1 : a].isalnum() or text[b : b + 1].isalnum() or words != words.strip():
        return "It starts or ends inside a word."
    if (why := doubt(text)) is not None:
        return why
    if _NUMBER_WORDS & set(re.findall(r"[a-z]+", words.lower())):
        return "It holds a number in words, which no rule reads."
    for claim in claims:
        rule = rules.get(claim.type)
        if rule is None or claim.tool != rule.claim.tool:
            return "It is not of a declared type."
        if claim.denied or claim.count is not None or claim.total:
            return "Only a rule may read a denial, a number of times or a total."
        if not set(claim.subject) <= set(rule.claim.subject_fields):
            return "Its subject has a field that the type does not have."
        if not set(claim.asserts) <= set(rule.names):
            return "It has a field that the type does not have."
        inside = [item for item in find(text, rule.fields) if item.start < b and item.end > a]
        if any(item.start < a or item.end > b for item in inside):
            return "It cuts a value in two."
        if len({item.field for item in inside}) < len(inside):
            return "It holds several values for one field."
        readable = {name: value for item in inside for name, value in item.values.items()}
        by_rule = {name for spec in rule.fields for name in spec.names}
        rest = _without(words, [(item.start - a, item.end - a) for item in inside])
        for name, value in [*claim.subject.items(), *claim.asserts.items()]:
            if name in by_rule:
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


def _stands_in(value: str, words: str) -> bool:
    return bool(value.strip()) and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", words) is not None


def _without(text: str, spans: Sequence[tuple[int, int]]) -> str:
    for start, end in reversed(spans):
        text = f"{text[:start]} {text[end:]}"
    return text


def _split(
    message: str, part: Part, accepted: dict[tuple[int, int], list[Claim]], why: str, by: str
) -> Iterator[Part]:
    at = part.quote.start
    for (start, end), claims in sorted(accepted.items()):
        if says_something(message[at:start]):
            yield unread(message, at, start, why, by)
        found = quote(message, start, end)
        kept = tuple(replace(c, text=found.text) for c in claims)
        yield Part(PartKind.CLAIM, found, "a statement that the judge found and rules checked", by, kept)
        at = end
    if says_something(message[at : part.quote.end]):
        yield unread(message, at, part.quote.end, why, by)
