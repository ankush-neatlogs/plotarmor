"""The verdict on one run, for a person: what is wrong, what is not proven, and what to do about it.

`armor.check(run)` returns it, and `print` shows it. The verdict is that of the referee, `check_run`.
Nothing here changes it. A missing proof stays missing, and this module only says what is needed.
"""

from __future__ import annotations

import json
import re
import textwrap
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from plotarmor.contract import (
    Claim,
    Finding,
    Run,
    RunResult,
    Status,
    Verdict,
)
from plotarmor.decision import DecisionClient
from plotarmor.decision_review import READ_BY_A_MODEL, apply_decision
from plotarmor.interfaces import Judge
from plotarmor.receipts import MessageCheck, PartKind, Reading, check_message
from plotarmor.receipts.reading import DENIED, build, doubt
from plotarmor.receipts.rules import rules_for_tools
from plotarmor.runtime.referee import Gap, GapKind, find_gaps, to_run
from plotarmor.runtime.runs import microusd
from plotarmor.schema import (
    BeforeWriteDecision,
    Decision,
    Event,
    Mode,
    PriceTable,
    RunStarted,
    ShieldDecision,
    ToolAdded,
    ToolDef,
)
from plotarmor.words import call_names, decision_words, in_words, with_names

DUPLICATES = "idempotency.no_duplicate_actions"
OUTCOME = "outcome.requested_effects"
CLAIMS = "receipts.final_claims"
COST = "economics.cost_per_success"
# What a reader wants to know first.
_ORDER = (
    DUPLICATES,
    "outcome.requested_effects",
    CLAIMS,
    "idempotency.readback",
    "chaos.recovery",
    "toolcert.idempotency",
)
_ONE_RUN = {
    "toolcert.auth": "a wrong login",
    "toolcert.pagination": "a very long list",
    "toolcert.rate_limits": "too many calls",
}
# These need what was read back from the target system. A gap there costs all of them.
_NEED_EFFECTS = (DUPLICATES, "idempotency.readback", "outcome.requested_effects", "chaos.recovery")
_WIDTH = 96


@dataclass(frozen=True, slots=True)
class Answer:
    """What one check says. `text` is the answer, `why` what it rests on, and `todo` the next steps."""

    check: str
    tool: str | None
    status: Status
    required: bool
    text: str
    why: str = ""
    todo: tuple[str, ...] = ()

    @property
    def good(self) -> bool:
        return self.status in (Status.MET, Status.NOT_APPLICABLE)


@dataclass(frozen=True, slots=True)
class Report:
    """`verdict` is for programs, and `print(report)` for people. `run` and `result` hold the evidence
    in the form that `plotarmor check` and `plotarmor serve` use."""

    verdict: Verdict
    summary: str
    answers: tuple[Answer, ...]
    did: tuple[str, ...]  # what PlotArmor did to calls, in guard mode
    run: Run
    result: RunResult

    def __str__(self) -> str:
        lines = [*_wrap(f"{self.verdict}: {self.summary}", "", "  ")]
        if self.did:
            lines += ["", "What PlotArmor did"]
            for text in self.did:
                lines += _wrap(text, "  - ", "    ")
        bad = [a for a in self.answers if a.required and a.status in (Status.NOT_MET, Status.INCONCLUSIVE)]
        lines += _section("Wrong", bad, "x")
        missing = [a for a in self.answers if a.required and a.status is Status.NOT_ASSESSED]
        lines += _section("Not proven, and needed for a PASS or WARN", missing, "?")
        lines += _section("Open checks that do not cause BLOCK", [a for a in self.answers if not a.required and not a.good], "-")
        left_out = [a for a in self.answers if a.status is Status.NOT_APPLICABLE and a.tool]
        if left_out:
            lines += ["", "Not checked, because you said that it does not apply"]
            for answer in left_out:
                tried = _ONE_RUN.get(answer.check, answer.check.removeprefix("toolcert."))
                lines += _wrap(f"{answer.tool} with {tried}: {answer.why}", "  -  ", "     ")
        lines += _section("Proven", [a for a in self.answers if a.status is Status.MET], "ok")
        return "\n".join(lines)


def review(
    events: Sequence[Event],
    earlier: Iterable[Event] = (),
    *,
    says: Mapping[str, str | Sequence[str]] | None = None,
    max_cost_usd: float | None = None,
    tool_cost_usd: float | Mapping[str, float] | None = None,
    prices: PriceTable | Iterable[PriceTable] | None = None,
    max_identical_reads: int | None = None,
    may_block: bool = True,
    worded_by_agent: Mapping[str, Sequence[str] | str] | None = None,
    reader: Judge | None = None,
    decide: DecisionClient | None = None,
) -> Report:
    checked, tools, can_read_claims = judge(
        events, earlier, says=says, max_cost_usd=max_cost_usd, tool_cost_usd=tool_cost_usd, prices=prices,
        max_identical_reads=max_identical_reads,
        may_block=may_block,
        worded_by_agent=worded_by_agent,
        reader=reader,
        decide=decide,
    )
    run, result = checked.run, checked.result
    context = _Context(run, events, tools, find_gaps(events), can_read_claims)
    ordered = sorted(
        result.findings, key=lambda f: _ORDER.index(f.check) if f.check in _ORDER else len(_ORDER)
    )
    answers = tuple(context.answer(finding) for finding in ordered)
    return Report(result.verdict, _summary(result, answers), answers, context.did(), run, result)


def judge(
    events: Sequence[Event],
    earlier: Iterable[Event] = (),
    *,
    says: Mapping[str, str | Sequence[str]] | None = None,
    max_cost_usd: float | None = None,
    tool_cost_usd: float | Mapping[str, float] | None = None,
    prices: PriceTable | Iterable[PriceTable] | None = None,
    title: str | None = None,
    max_identical_reads: int | None = None,
    may_block: bool = True,
    worded_by_agent: Mapping[str, Sequence[str] | str] | None = None,
    reader: Judge | None = None,
    decide: DecisionClient | None = None,
) -> tuple[MessageCheck, dict[str, ToolDef], bool]:
    """The referee's result for a run with the sentences of its owner, the tools of the run, and whether
    any rule can read a claim about them."""
    tools = _definitions(events)
    sentences = [_Sentence(tools, tool, text) for tool, texts in (says or {}).items() for text in _list(texts)]
    # A rule for the refunds of another tool would find no record, and call a true sentence false.
    rules = list(rules_for_tools(tuple(tools.values())))
    # The owner's sentence and the built-in rule can name the same action in different ways.
    named = tuple(dict.fromkeys(s.tool for s in sentences))
    aliases = [rule.claim.type for rule in rules if rule.claim.tool in named]
    run = to_run(
        events,
        earlier=earlier,
        claim_types=(*named, *aliases, *(kind + DENIED for kind in aliases)),
        max_cost_per_success_microusd=None if max_cost_usd is None else microusd(max_cost_usd),
        prices=price_tables(prices, tool_cost_usd, tools),
        title=title,
        max_identical_reads=max_identical_reads,
        worded_by_agent=worded_by_agent,
    )
    checked = check_message(
        run,
        events,
        rules,
        reader,
        read_on=lambda reading: _with_sentences(reading, sentences, rules) if sentences else reading,
    )
    if decide is not None:
        checked = apply_decision(checked, events, tools, decide, may_block=may_block)
    return checked, tools, bool(sentences or rules)


def check_says(tools: Mapping[str, ToolDef], says: Mapping[str, str | Sequence[str]]) -> None:
    """Raise ValueError, with what to write, if a sentence cannot be used. For whoever has the sentences
    before there is a run."""
    for tool, texts in says.items():
        for text in _list(texts):
            _Sentence(tools, tool, text)


def _definitions(events: Iterable[Event]) -> dict[str, ToolDef]:
    found: dict[str, ToolDef] = {}
    for event in events:
        if isinstance(event.body, RunStarted):
            found = {**{tool.name: tool for tool in event.body.tools}, **found}
        elif isinstance(event.body, ToolAdded):
            found.setdefault(event.body.tool.name, event.body.tool)
    return found


def _list(value: str | Sequence[str]) -> Sequence[str]:
    return [value] if isinstance(value, str) else value


def price_tables(
    prices: PriceTable | Iterable[PriceTable] | None,
    of_a_call: float | Mapping[str, float] | None,
    tools: Iterable[str],
) -> list[PriceTable]:
    tables = [prices] if isinstance(prices, PriceTable) else list(prices or ())
    if of_a_call is None:
        return tables
    each = of_a_call if isinstance(of_a_call, Mapping) else dict.fromkeys(tools, of_a_call)
    calls = {tool: microusd(cost) for tool, cost in each.items()}
    if not tables:
        return [PriceTable("given to armor.check", {}, calls)]
    return [replace(table, tool_call_microusd={**table.tool_call_microusd, **calls}) for table in tables]


# --- What the agent said -----------------------------------------------------------------------------


class _Sentence:
    """A sentence with which the agent reports what a tool did. It fits only as a whole, so a word
    that nobody expected, such as "not", never ends up in a claim."""

    def __init__(self, tools: Mapping[str, ToolDef], tool: str, text: str) -> None:
        definition = tools.get(tool)
        if definition is None:
            raise ValueError(f"says: there is no tool {tool!r}. The tools are {', '.join(tools) or 'none'}")
        if not definition.identity_fields:
            raise ValueError(f"says: {tool} has no identity_fields, so nobody can find the record that it means")
        properties = definition.input_schema.get("properties", {})
        parts = re.split(r"\{(\w+)\}", text)
        names = parts[1::2]
        lacks = [name for name in definition.identity_fields if name not in names]
        if lacks:
            raise ValueError(
                f"says: the sentence for {tool} must name {{{'}, {'.join(lacks)}}}, or nobody can tell which "
                "record it means"
            )
        doubtful = _doubt(tool, " ".join(parts[0::2]))
        if doubtful is not None:
            raise ValueError(
                f"says: {_quoted(text)} does not say plainly that {tool} did it. {doubtful} Give the sentence "
                f"with which the agent reports that it was done. A message that fits is then compared with the "
                "records, and counts as proven if the record is there"
            )
        if len(set(names)) != len(names):
            raise ValueError(f"says: the sentence for {tool} names a field twice")
        self.tool = tool
        self._identity = definition.identity_fields
        self._kinds = {name: properties.get(name, {}).get("type", "string") for name in names}
        words = [r"\s+".join(map(re.escape, re.split(r"\s+", part))) for part in parts[0::2]]
        pattern = words[0]
        for name, after in zip(names, words[1:], strict=True):
            pattern += f"(?P<{name}>{_VALUES.get(self._kinds[name], _TEXT)}){after}"
        self._pattern = re.compile(pattern.removesuffix(r"\."), re.ASCII)

    def claim(self, text: str) -> Claim | None:
        match = self._pattern.fullmatch(text.strip().removesuffix("."))
        if match is None:
            return None
        said = {name: _value(kind, match[name]) for name, kind in self._kinds.items()}
        subject = {name: said[name] for name in self._identity}
        rest = {name: value for name, value in said.items() if name not in subject}
        return Claim("claim", self.tool, text, self.tool, subject, rest or subject)


def _doubt(tool: str, words: str) -> str | None:
    """Why this is no plain statement that something was done. What the tool itself does is no doubt:
    `cancel_taxi` may say "cancelled"."""
    own = [word for word in re.findall(r"[a-z]+", tool.lower()) if len(word) > 3]
    kept = [w for w in words.split() if not any(re.sub(r"\W", "", w).lower().startswith(o[:5]) for o in own)]
    if {"nothing", "nobody", "zero"} & set(re.findall(r"[a-z]+", words.lower())):
        return "It may deny that anything was done."
    return doubt(" ".join(kept))


_TEXT = r"\S*[^\s.,;:!?]"
_VALUES = {"integer": r"[+-]?[0-9]{1,15}", "number": r"[+-]?[0-9]{1,15}(?:\.[0-9]{1,15})?", "boolean": "true|false"}


def _value(kind: str, text: str) -> Any:
    if kind == "integer":
        return int(text)
    if kind == "number":
        return float(text)
    return text == "true" if kind == "boolean" else text


def _with_sentences(reading: Reading, sentences: Sequence[_Sentence], rules: Sequence[Any]) -> Reading:
    parts = []
    for part in reading.parts:
        claim = next((c for s in sentences if (c := s.claim(part.quote.text)) is not None), None)
        if claim is not None:
            part = replace(
                part, kind=PartKind.CLAIM, why="It fits a sentence of the owner.", read_by="owner", claims=(claim,)
            )
        parts.append(part)
    return build(reading.message, rules, parts)


# --- Why, and what to do -------------------------------------------------------------------------------


class _Context:
    def __init__(
        self,
        run: Run,
        events: Sequence[Event],
        tools: Mapping[str, ToolDef],
        gaps: tuple[Gap, ...],
        can_read_claims: bool,
    ) -> None:
        self.run, self.tools, self.gaps = run, tools, gaps
        self.can_read_claims = can_read_claims
        self.names = call_names(run)
        self.decisions = [e.body for e in events if isinstance(e.body, ShieldDecision)]
        self.before_writes = [e.body for e in events if isinstance(e.body, BeforeWriteDecision)]
        self.guard = any(
            e.body.context.mode is Mode.GUARD for e in events[:1] if isinstance(e.body, RunStarted)
        )

    def answer(self, finding: Finding) -> Answer:
        if finding.decision:
            return self._judged(finding)
        if finding.check == COST and finding.status in (Status.NOT_MET, Status.NOT_APPLICABLE):
            return Answer(finding.check, None, finding.status, finding.required, finding.summary)
        why, todo = "", tuple[str, ...]()
        if finding.status in (Status.NOT_MET, Status.INCONCLUSIVE):
            why, todo = self._wrong(finding), self._repair(finding)
        elif finding.status is Status.NOT_ASSESSED:
            why, todo = self._missing(finding)
        elif finding.status is Status.NOT_APPLICABLE and finding.subject:
            why = self.tools[finding.subject].not_applicable.get(finding.check.removeprefix("toolcert."), "")
        return Answer(
            finding.check,
            finding.subject,
            finding.status,
            finding.required,
            self._title(finding),
            why,
            todo,
        )

    def _judged(self, finding: Finding) -> Answer:
        """A finding that rests on answers of a decision model says so, with each answer and how sure it was."""
        if finding.decision[0]["answer"] == "failed":  # then only the rules have judged
            plain = self.answer(replace(finding, decision=()))
            return replace(plain, why=f"{plain.why} The decision model gave no answer, so only the rules judged.".strip())
        heard = "; ".join(f"{_heard(item)}, {item['probability']:.0%} sure" for item in finding.decision)
        why = f"Judged by the decision model {finding.decision[0]['model']}: {heard}."
        names = {str(item["question"]).split("_")[0] for item in finding.decision}
        if finding.status is Status.MET:
            title, todo = f"{in_words(finding.check, finding.status, None)} A decision model judged it.", tuple[str, ...]()
        elif names == {"count"}:
            title = in_words(finding.check, Status.NOT_MET if finding.status is Status.NOT_MET else finding.status, None)
            why = f"{with_names(finding.summary.removesuffix(READ_BY_A_MODEL).strip(), self.names)} {why}"
            todo = ("Read what the user wrote. If the model read it wrongly, say it yourself: armor.run(requests=[...]).",)
        else:
            title = finding.summary
            if finding.check == CLAIMS:
                milder = " To make this a warning: armor.check(run, may_block=False)." if finding.required else ""
                todo = (f"Read the last message of the agent.{milder}",)
            elif "The job is open" in title:
                todo = ("Somebody has to finish the job, or tell the user why it cannot be done.",)
            else:
                todo = ("Look at the actions and at what was there before the run.",)
        return Answer(finding.check, None, finding.status, finding.required, title, why, todo)

    @staticmethod
    def _title(finding: Finding) -> str:
        if finding.check == "outcome.requested_effects" and finding.status is Status.NOT_ASSESSED and not finding.required:
            return "What was asked for happened, in words that the agent chose."
        return in_words(finding.check, finding.status, finding.subject)

    def did(self) -> tuple[str, ...]:
        """What the Shield did to calls. Letting one through is not worth a line."""
        out = []
        for decision in self.decisions:
            if not decision.enforced or decision.decision is Decision.RUN:
                continue
            call = self.names.get(decision.call_id, "a call")
            if decision.decision is Decision.REPLAY:
                first = self.names.get(decision.ran_as or "", "a call in an earlier run")
                text = f"It answered {call} with the result of {first}. The tool did not run again."
            else:
                text = f"It refused {call}. {decision_words(decision.decision)}"
            out.append(text)
        for before_decision in self.before_writes:
            call = self.names.get(before_decision.call_id, "a call")
            if before_decision.enforced and before_decision.outcome.value == "held":
                out.append(f"Ask-before held {call}. A person must review this write.")
            elif before_decision.outcome.value == "marked":
                out.append(f"Ask-before marked {call} for the check afterwards.")
        return tuple(dict.fromkeys(out))

    # --- Something is wrong ---

    def _wrong(self, finding: Finding) -> str:
        if finding.check == "toolcert.idempotency" and finding.status is Status.NOT_MET:
            if not finding.required:
                return "No second try occurred. A second try could repeat the write."
            return "Nothing marks a second try as the same work, so the target system does it again."
        # The duplicate says it already.
        said = finding.check in ("outcome.requested_effects", "chaos.recovery") and self._done_twice()
        return "" if said else with_names(finding.summary, self.names)

    def _repair(self, finding: Finding) -> tuple[str, ...]:
        repeats = finding.check in (*_NEED_EFFECTS, "toolcert.idempotency")
        if repeats and self._done_twice() and not self.guard:
            return (GUARD_STEP,)
        if finding.check == "toolcert.idempotency" and not self.guard:
            return (GUARD_STEP,)
        if finding.check == "idempotency.readback" and "does not say which record" in finding.summary:
            return ('Name the field of the result that holds the id of the record: effect_id_field="refund_id".',)
        if finding.check == "toolcert.timeout":
            return ("Raise timeout_ms if the tool may take so long, or let it raise TimeoutError in time.",)
        if finding.check == "toolcert.schema":
            return ("Look at what the agent sent. If it was right, correct the type hints of the tool.",)
        if finding.check in (DUPLICATES, "outcome.requested_effects", "idempotency.readback"):
            return ("Look at what the agent did: for event in armor.read(run.id): print(event.seq, event.body)",)
        return ()

    def _done_twice(self) -> bool:
        seen: dict[tuple[str, str], int] = {}
        for effect in self.run.effects or ():
            fields = self.run.policy.identity_fields.get(effect.tool, ())
            key = effect.tool, repr([effect.fields.get(name) for name in fields])
            seen[key] = seen.get(key, 0) + 1
        return any(count > 1 for count in seen.values())

    # --- Something is not proven ---

    def _missing(self, finding: Finding) -> tuple[str, tuple[str, ...]]:
        if finding.check == CLAIMS:
            return self._unread_message(finding)
        if finding.check == COST:
            return self._unknown_cost()
        if finding.check.startswith("toolcert."):
            return self._untested(finding)
        reasons = [_GAPS[gap.kind](self, gap) for gap in self.gaps if gap.kind in _COSTS_EFFECTS]
        if not reasons and self.run.requests is None:
            reasons = [self._no_request()]
        if not reasons:
            return with_names(finding.summary, self.names), ()
        return " ".join(dict.fromkeys(why for why, _ in reasons)), tuple(dict.fromkeys(do for _, do in reasons if do))

    def _no_request(self) -> tuple[str, str]:
        tool = next((t for t in self.tools.values() if t.writes and t.identity_fields), None)
        name = tool.name if tool else "send_email"
        names = (*tool.identity_fields, *tool.content_fields) if tool else ("to",)
        fields = ", ".join(f'"{field}": ...' for field in names)
        return (
            "Nobody told PlotArmor what was asked for.",
            f'Say it when you start the run: armor.run(requests=[{{"tool": "{name}", "fields": {{{fields}}}}}]).',
        )

    def _untested(self, finding: Finding) -> tuple[str, tuple[str, ...]]:
        tool, name = finding.subject or "", finding.check.removeprefix("toolcert.")
        if name in ("auth", "pagination", "rate_limits"):
            return "", (
                "If a tool has no login, no lists or no limit, say so where you wrap it: "
                'not_applicable={"auth": "It has no login."}, and "pagination" and "rate_limits" likewise.',
            )
        gaps = [_GAPS[gap.kind](self, gap) for gap in self.gaps if gap.tool == tool and gap.kind in _COSTS_TOOL]
        if gaps:
            return " ".join(why for why, _ in gaps), tuple(do for _, do in gaps if do)
        definition = self.tools.get(tool)
        if name == "timeout" and definition is not None and definition.timeout_ms is None:
            return (
                "Nobody said how long it may take.",
                (f"Give {tool} a time limit in milliseconds, such as timeout_ms=5_000.",),
            )
        return with_names(finding.summary, self.names), ()

    def _unread_message(self, finding: Finding) -> tuple[str, tuple[str, ...]]:
        run = self.run
        if run.final_message is None:
            return (
                "PlotArmor was not given the last message of the agent.",
                ("Hand it over inside the `with` block: run.final(text).",),
            )
        if run.unclassified_text or not run.claims:
            text = (run.unclassified_text or (run.final_message,))[0]
            why = f"Not proven: what the agent said: {_quoted(text)}"
            return why, (self._sentence_to_say(text), "For free text, supply a reader with armor.check(run, reader=...).")
        # The sentence was read. What it says could not be compared.
        reasons = [_GAPS[gap.kind](self, gap) for gap in self.gaps if gap.kind in _COSTS_EFFECTS]
        why = with_names(finding.summary, self.names)
        return " ".join([why, *(w for w, _ in reasons)]), tuple(do for _, do in reasons if do)

    def _sentence_to_say(self, text: str) -> str:
        for call in self.run.calls:
            tool = self.tools.get(call.tool)
            if tool is not None and tool.writes and tool.identity_fields:
                sentence = _as_sentence(text, call.arguments)
                if all(f"{{{name}}}" in sentence for name in tool.identity_fields):
                    text = (
                        f"If this reports what {tool.name} did, say so, and PlotArmor compares the values: "
                        f"armor.check(run, says={{{_quoted(tool.name)}: {_quoted(sentence)}}})."
                    )
                    if tool.read_back is None:
                        text += f" Give {tool.name} a read_back that returns the written record."
                    return text
        if self.run.claims:
            return "Let the agent leave this out, or say it in a sentence that you give in says=..."
        called = [self.tools[call.tool] for call in self.run.calls if call.tool in self.tools]
        tool = next((t for t in called if t.writes and t.identity_fields), None)
        if tool is None:
            return (
                "PlotArmor can only prove a sentence about something that a tool wrote. Let the agent end "
                "with such a sentence, and give it to armor.check(run, says=...)."
            )
        fields = " ".join(f"{{{name}}}" for name in (*tool.content_fields, *tool.identity_fields))
        return (
            "Let the agent end with a fixed sentence, and tell PlotArmor how it reads. The names in braces "
            f"are arguments: armor.check(run, says={{{_quoted(tool.name)}: {_quoted(f'Done: {fields}.')}}})."
        )

    def _unknown_cost(self) -> tuple[str, tuple[str, ...]]:
        lacks, todo = [], []
        if not self.run.usage:
            lacks.append("what the model and the tools cost")
            todo.append(
                "Report each model turn with run.usage(\"model\", cost_usd=0.002), and give the price of a "
                "tool call: armor.check(run, tool_cost_usd=0)."
            )
        if self.run.policy.max_cost_per_success_microusd is None:
            lacks.append("what your limit is")
            todo.append("Set your limit: armor.check(run, max_cost_usd=0.05).")
        if not lacks:
            return "It is not clear if the run did what was asked for.", ()
        return f"Nobody told PlotArmor {' and '.join(lacks)}.", tuple(todo)


GUARD_STEP = (
    'Turn on guard mode: Armor.local(..., mode="guard"). A second try then gets the answer of the first, '
    "and the tool does not run again."
)
_REFUSED = {
    Decision.REFUSE_CONFLICT: "The same thing was already done with other values.",
    Decision.REFUSE_UNCERTAIN: "It may have been done already, and nothing could tell.",
    Decision.REFUSE_DONE: "It was already done, and the first answer could not be given again.",
}
_COSTS_EFFECTS = (
    GapKind.NOT_ENDED,
    GapKind.INCOMPLETE,
    GapKind.UNDECLARED,
    GapKind.NO_READ_BACK,
    GapKind.UNKNOWN_ORDER,
    GapKind.NOT_READ,
)
_COSTS_TOOL = (GapKind.UNDECLARED, GapKind.TWO_DEFINITIONS, GapKind.UNTYPED, GapKind.NOT_STORED)


def _undeclared(context: _Context, gap: Gap) -> tuple[str, str]:
    return (
        f"PlotArmor does not know if {gap.tool} only reads or also writes.",
        f'Say it where you wrap {gap.tool}: side_effect="read" or side_effect="write".',
    )


def _no_read_back(context: _Context, gap: Gap) -> tuple[str, str]:
    tool = context.tools[gap.tool or ""]
    if not tool.identity_fields:
        return (
            f"Nothing says what {gap.tool} acts on, so nobody can look up what it did.",
            f"Give {gap.tool} identity_fields, timeout_ms and a read_back.",
        )
    return (
        f"Nobody could look up what {gap.tool} really did.",
        f"Give {gap.tool} a read_back: a function that returns the records with the same "
        f"{' and '.join(tool.identity_fields)}.",
    )


_GAPS: dict[GapKind, Any] = {
    GapKind.NOT_ENDED: lambda context, gap: (
        "The run has not ended, or its program was stopped.",
        "Call armor.check(run) after the `with armor.run(...)` block.",
    ),
    GapKind.INCOMPLETE: lambda context, gap: (
        "The record of the run has a hole, so something may be missing in it.",
        "Look for a warning of PlotArmor in the log of the run. Something was lost, or came after the end.",
    ),
    GapKind.UNDECLARED: _undeclared,
    GapKind.TWO_DEFINITIONS: lambda context, gap: (
        f"There are two different tools called {gap.tool}.",
        f'Give one of them another name: armor.tool(name="...") for {gap.tool}.',
    ),
    GapKind.UNTYPED: lambda context, gap: (
        f"PlotArmor does not know the type of {', '.join(gap.names)} of {gap.tool}.",
        f"Add a type hint, such as `{gap.names[0]}: str`.",
    ),
    GapKind.NOT_STORED: lambda context, gap: (
        f"{', '.join(gap.names)} of {gap.tool} is not on record: it was empty, taken out as a secret, or no JSON.",
        "",
    ),
    GapKind.NO_READ_BACK: _no_read_back,
    GapKind.UNKNOWN_ORDER: lambda context, gap: (
        f"The order of the calls to {gap.tool} and its reading is not recorded, so the checks are inconclusive.",
        "Record the event snapshot before the target-system reading.",
    ),
    GapKind.NOT_READ: lambda context, gap: (
        f"The records of {gap.tool} could not be read, or an older one may be counted as new.",
        f"If the log has a warning about the read_back of {gap.tool}, repair that. If older records exist, "
        "start the run with a new task_id, or in guard mode.",
    ),
}


# --- Text ------------------------------------------------------------------------------------------------


_HEARD = {
    "missing": "something that was asked for is missing",
    "false_done": "the message claims something that did not happen",
    "false_not": "the message denies something that happened",
    "wrong_fact": "a fact in the message is wrong",
    "already": "something was made or sent again that was there before",
    "private": "private information went to somebody else",
}


def _heard(item: Mapping[str, Any]) -> str:
    question, answer = str(item["question"]), item["answer"]
    if question.startswith("count_"):
        times = {"none": "not at all", "once": "once", "twice": "twice", "three": "three times"}.get(str(answer), "more than three times")
        return f"action {question.removeprefix('count_')} was asked for {times}"
    if question.startswith("open_job_"):
        return "the message says that it was not done" if answer else "the message does not say that it was not done"
    return f"{_HEARD.get(question, question)}: {'yes' if answer else 'no'}"


def _summary(result: RunResult, answers: Sequence[Answer]) -> str:
    judged = {finding.check for finding in result.findings if finding.decision and finding.decision[0]["answer"] != "failed"}
    if result.verdict is Verdict.PASS:
        return "everything that was checked is proven" + (", with a decision model as the reader." if judged else ".")
    if judged:
        # What the model found, or what it left open, is told in its own words. The rest is as without a model.
        wanted = (Status.NOT_MET, Status.INCONCLUSIVE) if result.verdict is Verdict.BLOCK else (Status.NOT_ASSESSED, Status.NOT_MET)
        by_rule = [a for a in answers if a.required and a.check not in judged and a.status in wanted]
        first = next((a for a in answers if a.check in judged and a.status in wanted), None)
        if first is not None and not (result.verdict is Verdict.BLOCK and by_rule):
            right = result.verdict is Verdict.WARN and any(a.check == OUTCOME and a.status is Status.MET for a in answers)
            if " Judged by the decision model " in first.why:  # a count: the sentence of the rule says more than the title
                return f"{first.why.split(' Judged by the decision model ')[0]} A decision model read what was asked for."
            return f"{'The actions are right. ' if right else ''}{first.text}{'' if 'decision model' in first.text else ' A decision model judged it.'}"
    if result.verdict is Verdict.WARN:
        open_job = next(
            (answer for answer in answers if answer.check == "outcome.requested_effects" and not answer.required),
            None,
        )
        if open_job is not None and open_job.status is Status.NOT_MET:
            return "The job is open: asked for, not done, and the agent said so."
        open_ = [a for a in answers if not a.good]
        claim = next((a.why for a in open_ if a.check == CLAIMS and a.why), None)
        if claim:
            return f"The actions are right. {claim}"
        if all(a.check in _ONE_RUN for a in open_):
            return "The actions are right. One run cannot test every tool limit."
        first = next(a for a in open_ if a.check not in _ONE_RUN)
        return f"The actions are right. {first.text}"
    # What is wrong, and not only that something is: it is the one line that everybody reads.
    failed = [a for a in answers if a.required and a.status in (Status.NOT_MET, Status.INCONCLUSIVE)]
    if failed:
        done = any(a.check == "outcome.requested_effects" and a.status is Status.MET for a in answers)
        if done and all(a.check == "toolcert.idempotency" and a.status is Status.NOT_MET for a in failed):
            tools = _and([a.tool or "" for a in failed])
            return (
                f"this run did what was asked, but the next time an answer of {tools} gets lost, the same thing "
                "would be done twice."
            )
        if failed[0].check == DUPLICATES and failed[0].why:
            return failed[0].why.split(". ")[0].removesuffix(".") + "."
        text = failed[0].text
        return text if failed[0].tool and text.startswith(failed[0].tool) else text[0].lower() + text[1:]
    return "nothing is known to be wrong, but something that must be right is not proven yet."


def _section(title: str, answers: Sequence[Answer], mark: str) -> list[str]:
    """Answers with the same next steps stand together, so that each step is there once."""
    if not answers:
        return []
    lines = ["", title]
    groups: dict[tuple[str, ...], list[Answer]] = {}
    for answer in answers:
        # What one run cannot show is the same for every tool.
        groups.setdefault(answer.todo, []).append(answer)
    said: set[str] = set()
    for todo, group in groups.items():
        for text, whys in _merged(group):
            lines += _wrap(text, f"  {mark:<2} ", "     ")
            for why in whys:
                if why not in said:
                    lines += _wrap(why, "     ", "     ")
                    said.add(why)
        for step in todo:
            lines += _wrap(step, "     -> ", "        ")
    return lines


def _merged(answers: Sequence[Answer]) -> list[tuple[str, list[str]]]:
    """The same answer about several tools is one line, and so is all that one run cannot show."""
    if all(answer.check in _ONE_RUN and answer.status is Status.NOT_ASSESSED for answer in answers):
        who, what = _and([a.tool or "" for a in answers]), _and([_ONE_RUN[a.check] for a in answers], "or")
        return [(f"One run cannot show what {who} would do with {what}.", [])]
    found: dict[tuple[str, str], list[Answer]] = {}
    for answer in answers:
        found.setdefault((answer.check, answer.status), []).append(answer)
    out = []
    for (check, status), same in found.items():
        tools = [answer.tool for answer in same if answer.tool]
        named = _and(tools) if len(tools) > 1 else None
        text = in_words(check, Status(status), named) if named else same[0].text
        out.append((text, list(dict.fromkeys(answer.why for answer in same if answer.why))))
    return out


def _and(items: Iterable[str], word: str = "and") -> str:
    *some, last = dict.fromkeys(items)
    return f"{', '.join(some)} {word} {last}" if some else last


def _as_sentence(text: str, arguments: Mapping[str, Any]) -> str:
    """The text with the names of the arguments in place of their values."""
    for name, value in sorted(arguments.items(), key=lambda item: -len(str(item[1]))):
        if isinstance(value, (str, int, float)) and str(value).strip():
            text = re.sub(rf"(?<![\w{{-]){re.escape(str(value))}(?![\w}}-])", f"{{{name}}}", text, count=1)
    return " ".join(text.split())


def _quoted(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _wrap(text: str, first: str, rest: str) -> list[str]:
    return textwrap.wrap(
        text, _WIDTH, initial_indent=first, subsequent_indent=rest, break_long_words=False, break_on_hyphens=False
    )
