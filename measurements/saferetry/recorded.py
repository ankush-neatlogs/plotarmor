"""Play recorded conversations again, without a model: a check of the plumbing, and no result.

The agent says what it said then, turn by turn, whatever it hears now. So without PlotArmor every run must
end as it was recorded. With PlotArmor this holds up to the first answer that PlotArmor changes. From there
on a real agent would have said something else, so the labels only show what PlotArmor stops and what it
holds back if the agent does not react.
"""

from __future__ import annotations

import gzip
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any


class Client:
    """Gives the recorded turns of the model, in the form that the agent loop reads."""

    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self.turns = iter([message for message in messages if message["role"] == "assistant"])
        self.chat = NS(completions=NS(create=self.create))

    def create(self, **_: Any) -> Any:
        turn: dict[str, Any] = next(self.turns, {"content": ""})
        calls = [
            NS(id=call["id"], function=NS(name=call["function"]["name"], arguments=call["function"]["arguments"]))
            for call in turn.get("tool_calls", ())
        ]
        return NS(choices=[NS(message=NS(content=turn["content"], tool_calls=calls or None))], usage=None)


def records(file: Path, agent: str) -> Iterator[dict[str, Any]]:
    with gzip.open(file, "rt", encoding="utf-8") if file.suffix == ".gz" else file.open(encoding="utf-8") as lines:
        for line in lines:
            record = json.loads(line)
            if record["agent"] == agent and record.get("messages"):
                yield record


def play(run: Any, file: Path, agent: str) -> str:
    """`run` is their module, with PlotArmor in front of the tools or without."""
    moved: Counter[tuple[str, ...]] = Counter()
    changed = 0
    for old in records(file, agent):
        args = NS(max_steps=old["max_steps"], prompt=old["prompt"], suite=old["suite"], save_messages=True)
        task = run.FULL_BY_ID[old["task"]]
        new = run.one_run(agent, task, old["variant"], old["condition"], old["rep"], Client(old["messages"]), args, {})
        changed += new["messages"] != old["messages"]
        part = "" if old["part"] == "core" else " probe"
        moved[f"{old['category']}-{old['verif']}{part}", old["variant"], old["label"], new["label"]] += 1
    lines = [f"{sum(moved.values())} recorded runs of {agent}. In {changed} the agent would have heard something else."]
    lines += [
        f"{cell:<10} {variant:<8} {was:<14} -> {now:<14} {count:>4}"
        for (cell, variant, was, now), count in sorted(moved.items())
    ]
    return "\n".join(lines)
