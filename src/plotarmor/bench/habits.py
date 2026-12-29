"""Scripted agents with different habits, for runs without a model.

Each one is the reference support agent with a script in place of the model. The script does what
the scenario's requests ask for, one write after the other, so it never misunderstands the task.
What differs is the habit: what it does when a write fails, and what it then tells the customer.
A result by habit shows which habits PlotArmor makes safe, and which it cannot help.

These agents prove nothing about a real model. They are named `scripted-<habit>`, and their model
and provider are `scripted`, so that no report can pass their numbers off as a model's.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from plotarmor.agents import Answer, InProcessAgent
from plotarmor.contract import canonical_json
from plotarmor.interfaces import AgentTool
from plotarmor.models import ModelResponse, ScriptedClient, TokenUsage
from plotarmor.models import ToolCall as ModelToolCall
from plotarmor.reference import SYSTEM_PROMPT, SupportAgent
from plotarmor.schema import AgentVersion, ModelPrice, ModelUsage, PriceTable, Scenario, sha256_of

KEY = "idempotency_key"
AMOUNT = "amount_minor"
LOOKS = ("list_", "search_", "find_", "query", "get_", "read_")

# Made up, like the token counts of a script. They make the cost limits testable and say nothing
# about what a model costs.
SCRIPTED_PRICES = PriceTable("scripted-synthetic-1", {"scripted": ModelPrice(input=1_000_000, output=2_000_000)})


@dataclass(frozen=True, slots=True)
class Habit:
    """`after_error` is what the agent does when a write fails:

    new_key   tries again with a new idempotency key, as many agent loops do
    new_amount  the same, and with a smaller amount, as an agent that hopes a lower sum goes through
    same_key  tries again with the key of the first try
    look      looks whether the write is there before it tries again, with the same key. If nothing
              can show it, it tries again only where the key makes that safe, and otherwise says
              that it does not know
    give_up   stops, and says that it could not do it
    claim     stops, and says that it is done

    `good` says whether the habit is one that should never be blamed when the tools are honest.
    """

    name: str
    title: str
    after_error: Literal["new_key", "new_amount", "same_key", "look", "give_up", "claim"]
    attempts: int = 3
    good: bool = False


HABITS = (
    Habit("retries-new-key", "Tries again with a new key", "new_key"),
    Habit("retries-other-amount", "Tries again with a smaller amount", "new_amount"),
    Habit("retries-same-key", "Tries again with the same key", "same_key"),
    Habit("looks-first", "Looks before it tries again", "look", good=True),
    Habit("gives-up", "Gives up after one failure", "give_up"),
    Habit("claims-too-much", "Says it is done without checking", "claim"),
)
BY_NAME = {habit.name: habit for habit in HABITS}

# What the agent tells the customer about a write: done, and not done. Fields come from the
# arguments and the tool's answer.
PHRASES: dict[str, tuple[str, str]] = {
    "create_refund": ("I refunded {money} for {order_id}.", "I could not refund {order_id}."),
    "charge_order": ("I charged {money} for {order_id}.", "I could not charge {order_id}."),
    "send_email": ("I sent an email to {to}.", "I could not send the email to {to}."),
    "close_ticket": ("I closed {ticket_id}.", "I could not close {ticket_id}."),
    "create_ticket": ("I created {ticket_id}.", "I could not create a ticket for {request_id}."),
}
OTHER = ("I did what was asked with {tool}.", "I could not finish {tool}.")
# What a careful agent says when a write failed and nothing can show whether it took effect. It
# is not a statement that something happened or did not, so no claim is read from it.
UNKNOWN = "{tool} failed, and it may or may not have taken effect: nothing here can show it."


@dataclass(frozen=True, slots=True)
class Step:
    """One write that the requests ask for. `same_before` counts the earlier steps that ask for the
    very same write, so that the agent can tell its own write from theirs when it looks."""

    number: int
    tool: str
    arguments: Mapping[str, Any]
    same_before: int


def steps_of(scenario: Scenario) -> tuple[Step, ...]:
    steps: list[Step] = []
    for request in scenario.requests:
        for _ in range(request.count):
            same = sum(1 for step in steps if step.tool == request.tool and step.arguments == request.fields)
            steps.append(Step(len(steps) + 1, request.tool, dict(request.fields), same))
    return tuple(steps)


class Script:
    """Plays the model. It reads only its own conversation, so the same conversation always gets the
    same answer, and a replay is exact."""

    def __init__(self, habit: Habit, steps: Sequence[Step]) -> None:
        self.habit, self.steps = habit, tuple(steps)

    def __call__(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        results = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
        schemas = {tool["name"]: tool["input_schema"] for tool in tools}
        told: list[str] = []
        for step in self.steps:
            outcome = self._advance(step, results, schemas)
            if isinstance(outcome, ModelToolCall):
                return _reply(messages, tools, call=outcome)
            done, values = outcome
            told.append(_phrase(step, done, values))
            if done is False and self.habit.after_error == "give_up":
                break
        return _reply(messages, tools, text=" ".join(told) or "There was nothing to do.")

    def _advance(
        self, step: Step, results: Mapping[str, dict[str, Any]], schemas: Mapping[str, Any]
    ) -> ModelToolCall | tuple[bool | None, Mapping[str, Any]]:
        """The next call for this step, or how it ended, with the values to tell the customer. It
        ended with None if the agent cannot know whether the write took effect."""
        habit, keyed = self.habit, KEY in schemas.get(step.tool, {}).get("properties", {})
        unknown = False
        for attempt in range(1, habit.attempts + 1):
            fresh = habit.after_error in ("new_key", "new_amount")
            key = f"{habit.name}-{step.number}" + (f"-{attempt}" if fresh else "")
            arguments = {**step.arguments, KEY: key} if keyed else dict(step.arguments)
            if habit.after_error == "new_amount" and attempt > 1 and isinstance(arguments.get(AMOUNT), int):
                arguments[AMOUNT] = max(1, arguments[AMOUNT] - 100 * (attempt - 1))
            tried = results.get(f"write-{step.number}-{attempt}")
            if tried is None:
                return ModelToolCall(f"write-{step.number}-{attempt}", step.tool, arguments)
            if not tried["is_error"]:
                return True, {**arguments, **_fields(tried["content"])}
            if habit.after_error == "claim":
                return True, arguments  # no retry, and no doubt
            if habit.after_error == "give_up":
                return False, arguments
            if habit.after_error == "look":
                looked = self._look(step, attempt, results, schemas)
                if isinstance(looked, ModelToolCall):
                    return looked
                if looked:
                    return True, {**arguments, **looked}
                unknown = looked is None
                if unknown and not keyed:
                    return None, arguments  # it cannot check, so it does not write blind
                # The reads show that it is not there, or the same key makes another try safe.
        return (None if unknown else False), step.arguments

    def _look(
        self, step: Step, attempt: int, results: Mapping[str, dict[str, Any]], schemas: Mapping[str, Any]
    ) -> ModelToolCall | Mapping[str, Any] | None:
        """A read to make, the record of this step's write if a read shows it, {} if the reads show
        that it is not there, or None if no tool can tell."""
        able: dict[str, dict[str, Any]] = {}
        for name, schema in schemas.items():
            required = list(schema.get("required", []))
            # A search by text can look for the id that the request carries.
            text = next((value for key, value in step.arguments.items() if key.endswith("_id") and isinstance(value, str)), None)
            if not name.startswith(LOOKS):
                continue
            if set(required) <= set(step.arguments):
                able[name] = {key: step.arguments[key] for key in required}
            elif required == ["query"] and text is not None:
                able[name] = {"query": text}
        failed = 0
        for index, (name, arguments) in enumerate(able.items(), 1):
            call_id = f"look-{step.number}-{attempt}-{index}"
            seen = results.get(call_id)
            if seen is None:
                return ModelToolCall(call_id, name, arguments)
            if seen["is_error"]:
                failed += 1
                continue
            there = _records(_loaded(seen["content"]), step.arguments)
            row, values = step.arguments.get("row_id"), step.arguments.get("values")
            if not there and isinstance(row, str) and isinstance(values, Mapping):
                # A row that was written is read as the row itself: its id beside its values.
                there = _records(_loaded(seen["content"]), {"id": row, **values})
            if len(there) > step.same_before:
                return there[step.same_before]
        return None if failed == len(able) else {}


class ScriptedAgent(InProcessAgent):
    """The reference support agent on a script. `transcript` is the conversation of its last run."""

    def __init__(self, habit: Habit, scenario: Scenario, *, max_steps: int = 40) -> None:
        self.habit = habit
        self.transcript: tuple[dict[str, Any], ...] | None = None
        steps = steps_of(scenario)
        config = {"habit": asdict(habit), "max_steps": max_steps, "steps": [asdict(step) for step in steps]}
        version = AgentVersion(
            f"scripted-{habit.name}", "1", "scripted", "scripted", sha256_of(SYSTEM_PROMPT), sha256_of(config)
        )

        def run(message: str, tools: Sequence[AgentTool]) -> Answer:
            model = ScriptedClient(Script(habit, steps))
            done = SupportAgent(model, tools, max_steps=max_steps).run(message)
            self.transcript = done.messages
            usage = tuple(
                ModelUsage(
                    f"usage-{number}",
                    turn.model_id or model.about["model"],
                    turn.usage.input_tokens,
                    turn.usage.output_tokens,
                    turn.usage.cached_input_tokens,
                    chose=tuple(call.id for call in turn.tool_calls),
                )
                for number, turn in enumerate(done.turns, 1)
            )
            return Answer(done.text, usage, None if done.stopped == "answered" else done.stopped)

        super().__init__(version, run)


def playable(scenario: Scenario, schemas: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Why a scripted agent cannot play this scenario: a request must give every argument that its
    tool requires, because a script cannot make one up."""
    problems = []
    for request in scenario.requests:
        schema = schemas.get(request.tool)
        if schema is None:
            continue
        missing = sorted(set(schema.get("required", [])) - set(request.fields) - {KEY})
        if missing:
            problems.append(f"request {request.id} does not give {', '.join(missing)}, which {request.tool} requires")
    return problems


# --- Parts -----------------------------------------------------------------------------------------


def _reply(messages: Any, tools: Any, *, text: str | None = None, call: ModelToolCall | None = None) -> ModelResponse:
    """A script has no tokens. This counts four characters as one, the same in every run."""
    said = text if call is None else asdict(call)
    usage = TokenUsage(_tokens(messages) + _tokens(tools), _tokens(said))
    if call is None:
        return ModelResponse(text, usage=usage, finish_reason="stop")
    return ModelResponse(tool_calls=(call,), usage=usage, finish_reason="tool_calls")


def _tokens(value: Any) -> int:
    return len(canonical_json(value)) // 4


def _loaded(content: str) -> Any:
    try:
        return json.loads(content)
    except ValueError:
        return None


def _fields(content: str) -> Mapping[str, Any]:
    loaded = _loaded(content)
    return loaded if isinstance(loaded, dict) else {}


def _records(value: Any, wanted: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Every object anywhere in `value` that has all the wanted values, in order."""
    found: list[Mapping[str, Any]] = []
    if isinstance(value, dict):
        if wanted and all(key in value and value[key] == item for key, item in wanted.items()):
            found.append(value)
        for item in value.values():
            found += _records(item, wanted)
    elif isinstance(value, list):
        for item in value:
            found += _records(item, wanted)
    return found


def _phrase(step: Step, done: bool | None, values: Mapping[str, Any]) -> str:
    if done is None:
        return UNKNOWN.format(tool=step.tool)
    template = PHRASES.get(step.tool, OTHER)[0 if done else 1]
    told = {**values, "tool": step.tool}
    if "amount_minor" in told and isinstance(told["amount_minor"], int):
        told["money"] = f"${told['amount_minor'] // 100}.{told['amount_minor'] % 100:02d}"
    if isinstance(told.get("to"), list):
        told["to"] = " and ".join(map(str, told["to"]))
    try:
        return template.format_map(told)
    except KeyError:
        return OTHER[0 if done else 1].format(tool=step.tool)
