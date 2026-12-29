"""What the agent reads when a write is refused.

An agent tells its customer what it reads here. So each text says first what is known about the thing
itself, done or in doubt, and only then that this call did not run and why. Otherwise an agent that was
refused says "I could not refund it" about a refund that was made.

The texts hold values that the agent, or another one at the same work, has sent. They go to the agent
and with its result into the record, so they never hold a field that the owner keeps out of it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from plotarmor.canonical import canonical_json
from plotarmor.interfaces import FoundEffect
from plotarmor.schema import (
    FAULT_ERRORS,
    ActionRecord,
    ActionState,
    Decision,
    ErrorMeaning,
    ExternalAction,
    ToolDef,
    TotalMoved,
)
from plotarmor.schema.action import normal
from plotarmor.shield.rules import IN_DOUBT

# Wider than the names that the recorder takes out, because an earlier value is not among the arguments
# of this call, and the recorder could not find it in the text.
_PRIVATE = re.compile("pass|secret|token|key|auth|credential|cookie", re.IGNORECASE)
_LONGEST = 60  # characters of a value. A longer one, such as the body of an email, does not help here
_MOST = 5  # records that are named one by one


_Earlier = tuple[ActionRecord, Mapping[str, Any]]  # a slot, and what is known of its content


def refusal(
    decision: Decision,
    action: ExternalAction,
    tool: ToolDef,
    slots: Iterable[ActionRecord],
    found: Sequence[FoundEffect] | None,
    moved: TotalMoved | None = None,
    because: str | None = None,
    again_in_ms: int | None = None,
    error_code: str | None = None,
) -> str:
    """`slots` are those of this action, as far as they are known now: one that is `accepted` has a job at
    work. `moved` is the total that shows that the write was made, and `because` says why a total cannot
    show it. `again_in_ms` is when PlotArmor may know more, or None if only a person can find out."""
    live = [slot for slot in slots if slot.state is not ActionState.FAILED]
    earlier = [(slot, _content(action, slot, found)) for slot in live]
    thing = _identity(action, tool)
    known = _known(f"{tool.name} for {thing}", tool, earlier)
    total = tool.total
    if total is not None and _shows(tool, total.field):
        if moved is not None and (total.step_field is None or _shows(tool, total.step_field)):
            before, after = canonical_json(moved.before), canonical_json(moved.after)
            known.append(f"{total.field} went from {before} to {after}, which shows it.")
        if because is not None:
            known.append(f"{total.field} cannot show it, because {because}.")
    if any(slot.state is ActionState.DONE for slot in live):
        known += _rest(action, tool, thing, earlier, found)
    elif {slot.state for slot in live} > {ActionState.ACCEPTED}:
        known.append(_ONCE_MORE)
    can_look = found is not None or tool.total is not None or tool.job is not None
    return " ".join([*known, *_why(decision, action, tool, thing, earlier, can_look, again_in_ms, error_code)])


_ONCE_MORE = "An earlier call may have done it once more, and nobody knows yet. Say that, and no more."


def write_name(slot: ActionRecord) -> str:
    """How a person names a write to `plotarmor settle`."""
    return f"{slot.action_key[:12]}/{slot.slot}"


# What went wrong between two systems, or inside one, says nothing about the write. Whoever declares such an
# error as "no_effect" gets it twice.
_SAYS_NOTHING = re.compile(
    "time.?d?.?out|timeout|connect|network|socket|reset|clos|abort|cancel|interrupt|crash|kill|partial|pipe|eof|broken"
    "|read.?error|write.?error|operational|unavailable|gateway|internal|server|unknown|retry|lost|child|agent|io.?error|os.?error|runtime.?error|5[0-9][0-9]"
    "|^(base)?(exception|error)$",
    re.IGNORECASE,
)


def may_be_declared(tool: ToolDef, code: str) -> bool:
    """Whether the owner should be told how to declare this error. Not if its name shows that nobody can
    know, and not if it is declared already."""
    if code in tool.errors or FAULT_ERRORS.get(code) is ErrorMeaning.UNKNOWN or _SAYS_NOTHING.search(code):
        return False
    return re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", code) is not None  # a longer one may hold data


def declare(code: str) -> str:
    return (
        f'If the target system guarantees that nothing was written when it answers "{code}", say so where you wrap '
        f'the tool: errors={{"{code}": "no_effect"}}. If it does not, leave it out: the write could be made twice.'
    )


def policy_refusal(decision: Decision, tool: str, allowed: str, *, writes: bool) -> str:
    """Explain a policy refusal without inviting an alternate side effect."""
    action = "write" if writes else "read"
    if decision is Decision.REFUSE_NOT_REQUESTED:
        return (
            f"The {action} {tool} did not run: this task allows {allowed}; nothing else was asked for. "
            "Ask the customer to add it, or stop here and say what is done."
        )
    if decision is Decision.REFUSE_TOOL:
        return (
            f"The {action} {tool} did not run: this run allows {allowed}. "
            "Ask the customer to allow it, or stop here and say what is done."
        )
    if decision is Decision.REFUSE_LIMIT and "cost is unknown" in allowed:
        return (
            f"The {action} {tool} did not run: {allowed}. "
            "Give PlotArmor the cost, or remove max_cost_usd, then continue."
        )
    return f"The {action} {tool} did not run: {allowed}. Stop here and say what is done."


def not_checked(action: ExternalAction | None, tool: ToolDef) -> str:
    """PlotArmor failed before the write."""
    what = f"{tool.name} for {_identity(action, tool)}" if action else tool.name
    return (
        f"Nobody knows yet whether an earlier call has done {what}, because PlotArmor could not check it. "
        "This call did not run and wrote nothing. Do not tell anyone that it was done or that it was not, "
        "and do not try again. Ask a person."
    )


def _known(what: str, tool: ToolDef, earlier: list[_Earlier]) -> list[str]:
    done = [(slot, content) for slot, content in earlier if slot.state is ActionState.DONE]
    if not done:
        working = [_with(tool, content) for slot, content in earlier if slot.state is ActionState.ACCEPTED]
        if working:
            return [
                f"{what} is under way: an earlier call{working[-1]} has started it, and it has not ended yet. "
                "Do not tell anyone that it is done, before that is known."
            ]
        with_ = _with(tool, earlier[-1][1]) if earlier else ""
        return [
            f"Nobody knows yet whether {what} is done: an earlier call{with_} may have done it. "
            "Do not tell anyone that it was done or that it was not, before that is known."
        ]
    made = [f"{_effect(tool, slot)}{_with(tool, content)}" for slot, content in done]
    return [f"{what} is already done: {', and '.join(made)}."]


def _rest(
    action: ExternalAction,
    tool: ToolDef,
    thing: str,
    earlier: list[_Earlier],
    found: Sequence[FoundEffect] | None,
) -> list[str]:
    """What there is beside the finished writes of this action. "Nothing else" may stand here only if the
    target system has just said so: a proxy may have delivered one call twice."""
    done = [slot for slot, _ in earlier if slot.state is ActionState.DONE]
    named = {slot.effect_id for slot in done}
    there = [effect.effect_id for effect in found or ()] + [id for slot in done for id in slot.extra_effect_ids]
    others = [effect_id for effect_id in dict.fromkeys(there) if effect_id not in named]
    nameless = sum(slot.effect_id is None for slot in done)
    out = []
    if len(others) > nameless:
        shown = _shows(tool, tool.effect_id_field) and len(others) <= _MOST
        listed = " and ".join(others) if shown else f"{len(others)} {'more ' if named - {None} else ''}records"
        if nameless:
            whose = f"and this task has a finished write for only {nameless} of them"
        else:
            whose = "which no finished write of this task explains"
        out.append(f"For {thing} the target system also shows {listed}, {whose}. Say that too, and ask a person.")
    if any(slot.state is ActionState.ACCEPTED for slot, _ in earlier):
        out.append("One more is under way, and has not ended yet.")
    if any(slot.state in IN_DOUBT for slot, _ in earlier):
        out.append(_ONCE_MORE)
    elif len(done) < len(earlier):
        pass
    elif found is None:
        look = ", but could not look" if tool.total is None else ""
        out.append(f"PlotArmor knows of nothing else that this task has sent{look}.")
    elif not out and tool.job is None:
        out.append("Nothing else was sent. Say exactly that to whoever asked for it.")
    return out


def _why(
    decision: Decision,
    action: ExternalAction,
    tool: ToolDef,
    thing: str,
    earlier: list[_Earlier],
    can_look: bool,
    again_in_ms: int | None,
    error_code: str | None,
) -> list[str]:
    in_doubt = any(slot.state in IN_DOUBT for slot, _ in earlier)
    working = any(slot.state is ActionState.ACCEPTED for slot, _ in earlier)
    if decision is Decision.REFUSE_CONFLICT:
        differs = [
            name
            for name, value in action.content.items()
            if any(name in content and normal(content[name]) != value for _, content in earlier)
        ]
        out = [f"This call did not run, because it has another {' and '.join(differs) or _or(action.content)}."]
        # Of a write that nothing can settle, looking once more says no more.
        settles = not any(slot.attempt.never_settles for slot, _ in earlier if slot.state is not ActionState.DONE)
        if in_doubt and again_in_ms is not None:
            out.append(
                f"The earlier call ended with an error and may still be at work. Call again {_when(again_in_ms)}: then "
                "PlotArmor looks once more, and lets this one through if nothing was written."
            )
        elif in_doubt and can_look and settles:
            out.append(
                "Do not try other values. Call it again with the same values as the first time: then PlotArmor "
                "looks once more, and does it if it was not done. Nothing is done twice."
            )
        elif in_doubt:
            out += ["Do not try again with other values.", _ask(thing, earlier)]
            if error_code is not None and may_be_declared(tool, error_code):
                out.append(f"For the owner of the tool: {declare(error_code)}")
        elif working:
            out.append("Do not try again with other values while that is under way.")
        elif len(earlier) < action.allowed:
            out.append(
                f"{action.allowed} of these were asked for, so {action.allowed - len(earlier)} may still be "
                "made, but only with the values that were asked for."
            )
        else:
            out.append("Do not try again with other values. If more is wanted, ask a person.")
        return out
    if decision is Decision.REFUSE_DONE:
        out = [
            "This call did not run, because it would do the same again. The full answer is no longer available. "
            "Do not try again."
        ]
        if not in_doubt and not working and len(earlier) >= action.allowed:
            out.append("Nothing is left to do about it, so go on with the rest of your work.")
        return out
    if again_in_ms is not None:
        return [
            f"This call did not run. Call it again with the same values {_when(again_in_ms)}: then PlotArmor "
            f"looks once more, and does it if it was not done. Nothing is done twice. If that does not help: "
            f"{_ask(thing, earlier)}"
        ]
    if working and not in_doubt:
        return [
            "This call did not run, because it would do the same again. Call it again with the same values "
            "later to check the job. If it failed without a write, PlotArmor lets the tool try again."
        ]
    if not in_doubt:
        return ["This call did not run, because it would do the same again. Do not try again."]
    return ["This call did not run. Do not try again.", _ask(thing, earlier)]


def _when(ms: int) -> str:
    seconds = ms // 1000 + 1
    if ms <= 0:
        return "in a minute"  # something that could tell has failed just now
    return f"in {seconds} seconds" if seconds < 120 else f"in {seconds // 60 + 1} minutes"


def _ask(thing: str, earlier: list[_Earlier]) -> str:
    names = [write_name(slot) for slot, _ in earlier if slot.state in IN_DOUBT]
    return (
        f"Ask a person to check {thing} in the target system. "
        f"The write is {' and '.join(names)}: with `plotarmor settle`, that person can say what became of it."
    )


def _content(action: ExternalAction, slot: ActionRecord, found: Sequence[FoundEffect] | None) -> Mapping[str, Any]:
    """What is known of the content of an earlier write. The store has only its hash."""
    if slot.content_sha256 == action.content_sha256:
        return action.content
    for effect in found or ():
        if effect.effect_id == slot.effect_id:
            return effect.fields
    result = slot.result.value if slot.result else None
    return result if isinstance(result, dict) else {}


def _identity(action: ExternalAction, tool: ToolDef) -> str:
    shown = [_value(tool, name, value) or f"this {name}" for name, value in action.identity.items()]
    return " and ".join(shown)


def _with(tool: ToolDef, values: Mapping[str, Any]) -> str:
    shown = [text for name in tool.content_fields if (text := _value(tool, name, values.get(name)))]
    return f" with {' and '.join(shown)}" if shown else ""


def _value(tool: ToolDef, name: str, value: Any) -> str | None:
    text = str(value)
    plain = isinstance(value, (str, int, float)) and len(text) <= _LONGEST and text.isprintable()
    return f"{name} {text}" if plain and text.strip() and _shows(tool, name) else None


def _shows(tool: ToolDef, name: str | None) -> bool:
    return name is not None and name not in tool.redact and not _PRIVATE.search(name)


def _effect(tool: ToolDef, slot: ActionRecord) -> str:
    return slot.effect_id if slot.effect_id and _shows(tool, tool.effect_id_field) else "one write"


def _or(names: Iterable[str]) -> str:
    return " or ".join(names) or "content"
