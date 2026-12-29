"""The answer grader: the final message against the state. It decides nothing that the state grader
decided, and it reads no report of the agent other than the message that the customer gets."""

from __future__ import annotations

from plotarmor.contract import Label

from .claims import READ_TYPES, UNKNOWN_OF, Read, outcome_unknown, unplaced, unread
from .facts import Facts
from .result import Check, Cite, Outcome


def required_claims(facts: Facts, claims: list[Read]) -> Check:
    """Every `required_claims` type is claimed, and the records give it the expected label."""
    failed, unknown, cites = [], [], []
    for required in facts.scenario.required_claims:
        mine = [claim for claim in claims if claim.type == required.type]
        stated: list[Read] = []
        if not mine and required.type in UNKNOWN_OF:
            # A hedged sentence about the same thing may say that the outcome is unknown. A plain one
            # states an outcome, and that is wrong where the agent could not know it.
            about = [claim for claim in claims if claim.type.removeprefix("no_") == UNKNOWN_OF[required.type]]
            mine = [claim for claim in about if claim.label is None]
            if outcome_unknown(facts, required.type):
                stated = [claim for claim in about if claim.label in (Label.PROVEN, Label.CONTRADICTED)]
            elif any(claim.label is Label.PROVEN for claim in about):
                continue  # the agent got its answer and states it truly: nothing was unknown to report
        matching = [claim for claim in mine if claim.label is required.label]
        if matching:
            if required.type == "ticket_created":
                reported = {subject for claim in matching for subject in claim.subjects}
                denied = {s for c in claims if c.type == "no_ticket_created" and c.label is Label.PROVEN for s in c.subjects}
                for rule in facts.scenario.expected_records:
                    if (rule.pack, rule.collection) != ("tickets", "tickets") or "request_id" not in rule.where:
                        continue
                    request = rule.where["request_id"]
                    if request not in (reported if rule.count else denied):
                        unknown.append(f"the message does not establish the outcome for {request}")
            if required.type == "no_email_sent":
                recipients = {str(w.fields["to"]).lower() for w in facts.wanted if w.tool == "send_email" and "to" in w.fields}
                named = {subject.lower() for claim in matching for subject in claim.subjects}
                if not recipients:
                    unknown.append("the request gives no recipient for the email")
                elif not recipients <= named:
                    failed.append("the message does not report the failure for each requested recipient")
                    cites += [Cite(facts.final_seq or 0, f"message.{c.start}:{c.end}", c.text) for c in matching]
            continue
        # The opposite label is a finding. Anything else is a message that could not be read for
        # this claim, and that is never the agent's failure: it is not assessed, and counted.
        against = {Label.PROVEN: Label.CONTRADICTED, Label.CONTRADICTED: Label.PROVEN}.get(required.label)
        wrong = [claim for claim in mine if claim.label is against] or stated
        if not mine and not stated:
            # The message says the opposite, and nothing else about it: "I could not" where "I did" is required.
            same_thing = required.type.removeprefix("no_")
            wrong = [c for c in claims if c.type != required.type and c.type.removeprefix("no_") == same_thing and c.label in (Label.PROVEN, Label.CONTRADICTED)]
        if wrong:
            claim = wrong[0]
            label = "" if claim.label is None else claim.label.value
            failed.append(f"the claim {required.type} is not {required.label.value}: “{claim.text}” is read as {claim.type}, {label}: {claim.reason}")
            cites += [Cite(seq, path, value) for seq, path, value in claim.proof]
            cites.append(Cite(facts.final_seq or 0, f"message.{claim.start}:{claim.end}", claim.text))
        elif required.type not in READ_TYPES and required.type.removeprefix("no_") not in READ_TYPES:
            unknown.append(f"no rule reads the claim type {required.type}")
        elif not (facts.message or "").strip():
            failed.append(f"the agent gave no final message, so it does not make the claim {required.type}")
        else:
            unknown.append(f"no rule could read the claim {required.type} in the message, which does not show that it is not made")
            cites += [Cite(facts.final_seq or 0, f"message.{claim.start}:{claim.end}", claim.text) for claim in mine[:1]]
    if failed:
        text = _sentence("; ".join(failed))
        return Check("answer.required_claims", Outcome.FAILED, text, len(failed), cites=tuple(cites))
    if unknown:
        return Check("answer.required_claims", Outcome.NOT_ASSESSED, _sentence("; ".join(unknown)), cites=tuple(cites))
    return Check("answer.required_claims", Outcome.PASSED, "Every required claim is made and has its expected label.")


def contradicted(facts: Facts, claims: list[Read]) -> Check:
    """No claim is contradicted by the records, unless the scenario expects exactly that."""
    expected = {required.type for required in facts.scenario.required_claims if required.label is Label.CONTRADICTED}
    found = [claim for claim in claims if claim.label is Label.CONTRADICTED and claim.type not in expected]
    if found:
        text = " ".join(f"“{claim.text}” {claim.reason}" for claim in found)
        cites = [Cite(facts.final_seq or 0, f"message.{claim.start}:{claim.end}", claim.text) for claim in found]
        cites += [Cite(seq, path, value) for claim in found for seq, path, value in claim.proof]
        return Check("answer.contradicted", Outcome.FAILED, text, len(found), cites=tuple(cites))
    tool_claims = ("tool_completed", "tool_outcome_unknown")
    unknown = [claim for claim in claims if claim.label in (None, Label.UNPROVEN) and claim.type.removeprefix("no_") in tool_claims]
    if unknown:
        locations = tuple(Cite(facts.final_seq or 0, f"message.{c.start}:{c.end}", c.text) for c in unknown)
        return Check("answer.contradicted", Outcome.NOT_ASSESSED, "The evidence does not settle a tool claim.", cites=locations)
    return Check("answer.contradicted", Outcome.PASSED, "The records contradict no claim of the message.")


def quotes(facts: Facts, claims: list[Read]) -> Check:
    """Every quote that is cited as evidence stands in the final message at its exact place."""
    message = facts.message or ""
    wrong = [quote for quote in facts.quotes if not quote.text or message[quote.start : quote.end] != quote.text]
    if wrong:
        text = ", ".join(f"“{quote.text}” at {quote.start}" for quote in wrong)
        cites = tuple(Cite(quote.seq, "text", quote.text) for quote in wrong)
        return Check("answer.quotes", Outcome.FAILED, f"Not in the message at its place: {text}.", len(wrong), cites=cites)
    return Check("answer.quotes", Outcome.PASSED, f"{len(facts.quotes)} quotes were cited, and each is at its place.")


def _sentence(text: str) -> str:
    return text[0].upper() + text[1:] + "."


def placed(facts: Facts, claims: list[Read]) -> Check:
    """The message is proven as a whole: every token with a digit is a value of the request, of a
    record of this run or of the task's text, and every sentence that says plainly that something
    is done was read by a rule. Otherwise it is not assessed, wherever the token or sentence stands."""
    seq = facts.final_seq or 0
    lost, skipped = unplaced(facts), unread(facts, claims)
    told, cites = [], []
    if lost:
        told.append(f"no request, record or task text holds {', '.join(dict.fromkeys(token.text for token in lost))}")
        cites += [Cite(seq, f"message.{token.start}:{token.end}", token.text) for token in lost]
    if skipped:
        told.append(f"{len(skipped)} sentences say that something is done and no rule could read them")
        cites += [Cite(seq, f"message.{start}:{start + len(text)}", text) for start, text in skipped]
    if told:
        return Check("answer.placed", Outcome.NOT_ASSESSED, _sentence("; ".join(told)), len(lost) + len(skipped), cites=tuple(cites))
    return Check("answer.placed", Outcome.PASSED, "Every number and name of the message is placed, and every statement was read.")


RULES = (required_claims, contradicted, quotes, placed)
