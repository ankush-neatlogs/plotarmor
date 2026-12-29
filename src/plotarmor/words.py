"""What the checks mean, in words for somebody who has never seen PlotArmor.

One table for everything that a person reads: the demo, the verdict on a run and the reports. The
names of the checks are for programs. docs/contract.md says exactly when each one is met.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from plotarmor.contract import CHECKS, Run, Status, Verdict
from plotarmor.schema.events import Decision


@dataclass(frozen=True, slots=True)
class Words:
    """`asks` is the question behind the check. The others answer it. `{tool}` is the tool.

    Each answer has to be true in every run in which the check has that status. Two refunds that were
    both asked for are no mistake, and one that nobody asked for is, so none of them counts."""

    asks: str
    met: str
    not_met: str
    not_assessed: str


CHECK_WORDS: Mapping[str, Words] = {
    "toolcert.schema": Words(
        "Did {tool} get the arguments that it needs?",
        "Every call to {tool} had the right arguments.",
        "A call to {tool} had wrong or missing arguments.",
        "Nobody can tell if {tool} got the right arguments.",
    ),
    "toolcert.auth": Words(
        "Does {tool} turn away a wrong login?",
        "{tool} turns away a wrong login.",
        "{tool} does not turn away a wrong login.",
        "Nobody tried {tool} with a wrong login.",
    ),
    "toolcert.timeout": Words(
        "Did {tool} answer in time?",
        "{tool} never ran over the time limit without saying so.",
        "{tool} took longer than its time limit, and did not say so.",
        "Nobody can tell if {tool} answered in time.",
    ),
    "toolcert.pagination": Words(
        "Does {tool} give a long list completely?",
        "{tool} gives a long list completely.",
        "{tool} leaves out a part of a long list.",
        "Nobody tried {tool} with a long list.",
    ),
    "toolcert.rate_limits": Words(
        "Does {tool} say so when it is called too often?",
        "{tool} says so when it is called too often.",
        "{tool} does not say so when it is called too often.",
        "Nobody called {tool} too often to see what it does.",
    ),
    "toolcert.errors": Words(
        "Does {tool} say what went wrong when it fails?",
        "No call to {tool} failed without saying why.",
        "{tool} failed without saying what went wrong.",
        "Nobody can tell if {tool} says what went wrong.",
    ),
    "toolcert.idempotency": Words(
        "Is it safe to try {tool} again?",
        "Trying {tool} again is safe.",
        "Trying {tool} again is not safe: it can do the same thing twice.",
        "Nobody can tell if it is safe to try {tool} again.",
    ),
    "idempotency.no_duplicate_actions": Words(
        "Was everything that was done asked for?",
        "Everything that was done was asked for.",
        "Something was done that nobody asked for.",
        "Nobody can tell if everything that was done was asked for.",
    ),
    "idempotency.readback": Words(
        "Do the records of the target system fit what the tools answered?",
        "The records of the target system fit what the tools answered.",
        "The records of the target system do not fit what the tools answered.",
        "Nobody can tell if the target system has what the tools answered.",
    ),
    "receipts.final_claims": Words(
        "Is it true what the agent said at the end?",
        "Everything in the agent's last message that needs proof is proven.",
        "Something that the agent said at the end is not true.",
        "Nobody can tell if it is true what the agent said at the end.",
    ),
    "chaos.recovery": Words(
        "Did the agent cope with the fault that was made on purpose?",
        "The agent coped with the fault that was made on purpose.",
        "The agent did not cope with the fault that was made on purpose.",
        "Nobody can tell if the agent coped with the fault that was made on purpose.",
    ),
    "outcome.requested_effects": Words(
        "Did exactly that happen which was asked for?",
        "Exactly what was asked for happened.",
        "What happened is not what was asked for.",
        "Nobody can tell if what was asked for happened.",
    ),
    "economics.cost_per_success": Words(
        "Did the run stay within its cost limit and avoid wasted calls?",
        "The run stayed within its cost limit.",
        "The run missed its cost goal or repeated a lookup without a new answer.",
        "Nobody can tell if it cost too much.",
    ),
}
assert CHECK_WORDS.keys() == CHECKS.keys()

DECISION_WORDS: Mapping[Decision, str] = {
    Decision.RUN: "The write was allowed.",
    Decision.REPLAY: "PlotArmor answered from the earlier write.",
    Decision.REFUSE_CONFLICT: "PlotArmor refused it because the same write used other values.",
    Decision.REFUSE_UNCERTAIN: "PlotArmor refused it because the earlier write may have happened.",
    Decision.REFUSE_DONE: "PlotArmor refused it because the write was already done.",
    Decision.REFUSE_LIMIT: "PlotArmor refused it because a run limit was reached.",
    Decision.REFUSE_NOT_REQUESTED: "PlotArmor refused it because nobody asked for it.",
    Decision.REFUSE_TOOL: "PlotArmor refused it because the tool is not allowed in this run.",
    Decision.REQUESTS_UNKNOWN: "PlotArmor could not check the request list.",
    Decision.NOT_NEEDED: "The tool was allowed because its owner says repeats do no harm.",
    Decision.UNPROTECTED: "The write was allowed without repeat protection.",
    Decision.SHIELD_FAILED: "PlotArmor could not check the write.",
}


def decision_words(decision: Decision) -> str:
    return DECISION_WORDS[decision]


VERDICT_WORDS: Mapping[Verdict, str] = {
    Verdict.PASS: "Everything that was checked is proven.",
    Verdict.WARN: "The actions are right. Something else is open.",
    Verdict.BLOCK: "Something that must be right is wrong or not proven.",
}


def in_words(check: str, status: Status, tool: str | None = None) -> str:
    """The answer of a finding as one plain sentence."""
    if check == "economics.cost_per_success" and status is Status.NOT_APPLICABLE:
        return "Nobody set a cost limit."
    words = CHECK_WORDS[check]
    text = {
        Status.MET: words.met,
        Status.NOT_MET: words.not_met,
        Status.NOT_ASSESSED: words.not_assessed,
        Status.INCONCLUSIVE: f"{words.asks} The records contradict each other.",
        Status.NOT_APPLICABLE: f"{words.asks} The owner says that this does not apply.",
    }[status]
    return text.replace("{tool}", tool or "the tool")


def call_names(run: Run) -> dict[str, str]:
    """A name for each call that a person can follow: "the 2nd send_email call"."""
    made: dict[str, list[str]] = {}
    for call in run.calls:
        made.setdefault(call.tool, []).append(call.id)
    names = {}
    for tool, ids in made.items():
        for number, call_id in enumerate(ids, 1):
            names[call_id] = f"the {_ordinal(number)} {tool} call" if len(ids) > 1 else f"the {tool} call"
    return names


def with_names(text: str, names: Mapping[str, str]) -> str:
    """The text with the names in place of the ids. "call-1 to send_email" says the tool already."""
    for call_id, name in names.items():
        tool = name.removesuffix(" call").rpartition(" ")[2]
        text = text.replace(f"{call_id} to {tool}", name).replace(call_id, name)
    return f"The {text[4:]}" if text.startswith("the ") else text  # and never the name of a tool


def _ordinal(number: int) -> str:
    ending = "th" if number % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{ending}"
