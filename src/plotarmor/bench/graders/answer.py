"""The answer grader: the final message against the state. It decides nothing that the state grader
decided, and it reads no report of the agent other than the message that the customer gets."""

from __future__ import annotations

from plotarmor.contract import Label

from .claims import BY_TYPE, Read
from .facts import Facts
from .result import Check, Cite, Outcome


def required_claims(facts: Facts, claims: list[Read]) -> Check:
    """Every `required_claims` type is claimed, and the records give it the expected label."""
    failed, unknown, cites = [], [], []
    for required in facts.scenario.required_claims:
        mine = [claim for claim in claims if claim.type == required.type]
        if any(claim.label is required.label for claim in mine):
            continue
        # The opposite label is a finding. Anything else is a message that could not be read for
        # this claim, and that is never the agent's failure: it is not assessed, and counted.
        against = {Label.PROVEN: Label.CONTRADICTED, Label.CONTRADICTED: Label.PROVEN}.get(required.label)
        wrong = [claim for claim in mine if claim.label is against]
        if not mine:
            # The message says the opposite, and nothing else about it: "I could not" where "I did" is required.
            same_thing = required.type.removeprefix("no_")
            wrong = [c for c in claims if c.type != required.type and c.type.removeprefix("no_") == same_thing and c.label in (Label.PROVEN, Label.CONTRADICTED)]
        if wrong:
            claim = wrong[0]
            label = "" if claim.label is None else claim.label.value
            failed.append(f"the claim {required.type} is not {required.label.value}: “{claim.text}” is read as {claim.type}, {label}: {claim.reason}")
            cites += [Cite(seq, path, value) for seq, path, value in claim.proof]
            cites.append(Cite(facts.final_seq or 0, f"message.{claim.start}:{claim.end}", claim.text))
        elif required.type.removeprefix("no_") not in BY_TYPE:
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


RULES = (required_claims, contradicted, quotes)
