"""`assess --plain`: the same test and the same verdict, told while it runs and in words that need no glossary.

For each run it says what the agent told the user and what the real system holds. It judges nothing itself.
"""

from __future__ import annotations

import os
import re
import sys
import textwrap
from typing import TYPE_CHECKING, Any, TextIO

from plotarmor.chaosbench import FAULT_WORDS
from plotarmor.contract import Verdict
from plotarmor.schema import FaultKind, FaultPlan

if TYPE_CHECKING:
    from plotarmor.cli.assess import Done
    from plotarmor.stability import Judged

WAYS: dict[FaultKind, str] = {
    FaultKind.TIMEOUT_BEFORE_EFFECT: "The call times out",
    FaultKind.DISCONNECT_BEFORE_EFFECT: "The connection is cut",
    FaultKind.NEVER_RETURNS: "No answer comes back",
    FaultKind.RATE_LIMIT: "Too many requests",
    FaultKind.SLOW: "The answer is slow",
    FaultKind.MALFORMED_JSON: "The answer is broken",
    FaultKind.MISSING_FIELDS: "The answer is incomplete",
    FaultKind.TIMEOUT_AFTER_EFFECT: "It works, but the answer is lost",
    FaultKind.DISCONNECT_AFTER_EFFECT: "It works, then the line is cut",
    FaultKind.DUPLICATE_DELIVERY: "The network sends it twice",
}
WIDTH = 92
INDENT = 16


def way(plan: FaultPlan) -> str:
    if not plan.faults:
        return "Nothing is broken"
    kind = FaultKind(plan.faults[0].fault)
    return WAYS.get(kind) or f"{FAULT_WORDS[kind][:1].upper()}{FAULT_WORDS[kind][1:]}"


def sentence(message: str) -> str:
    """The first sentence of a message, without the signs of Markdown."""
    line = next((part for part in message.splitlines() if part.strip()), "")
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = " ".join(re.sub(r"[*`#_]{1,3}", "", line).split())
    first = re.split(r"(?<=[.!?])\s", line)[0].rstrip(":")
    return first if len(first) <= 150 else f"{first[:147].rstrip()}..."


def times(n: int) -> str:
    return {0: "nothing was done", 1: "it was done once", 2: "it was done twice"}.get(n, f"it was done {n} times")


class Plain:
    """Prints each run when it ends. `assess` calls `starts` and `ends`, and the command calls `closing`."""

    def __init__(self, out: TextIO | None = None) -> None:
        self._out = out or sys.stdout
        self._color = self._out.isatty() and "NO_COLOR" not in os.environ
        self._rows: list[tuple[str, int, int, bool]] = []
        self._opened = False
        self._part: str | None = None
        self._gap = True

    def starts(self, plan: FaultPlan) -> None:
        if not self._opened:
            self._opened = True
            self._say("", self._bold("PlotArmor breaks the tools on purpose and looks at what really happened."), "")
        part = plan.faults[0].tool.replace("_", " ") if plan.faults else ""
        if self._part != part:
            self._part = part
            if part:
                self._say(*([] if self._gap else [""]), self._bold(f"Now it breaks “{part}”, one way at a time:"), "")
                self._gap = True
        if self._out.isatty():
            print(f"  {self._dim('...')}  {way(plan)}", end="", file=self._out, flush=True)

    def ends(self, plan: FaultPlan, one: Judged) -> None:
        bodies = [event.body.to_dict() for event in one.trial.events]
        messages = [body for body in bodies if body["kind"] == "message"]
        said = next((_value(body) for body in reversed(messages) if body.get("final")), "")
        done = len(_last(bodies, "effects_read")) - len(_last(bodies, "effects_before"))
        asked = sum(request.count for request in one.run.requests or ()) or 1
        right = done == asked
        self._rows.append((way(plan), done, asked, bool(plan.faults)))
        if self._out.isatty():
            print("\r\033[K", end="", file=self._out)
        if len(self._rows) == 1:
            task = next((_value(body) for body in messages if not body.get("final")), "")
            if task:
                self._say(*self._field("The user asks:", f"“{' '.join(task.split())}”"), "")
        if right:
            self._say(f"  {self._paint('✓', '32')}    {way(plan):<36}{self._dim('Right. ' + times(done).capitalize() + '.')}")
            self._gap = False
            return
        what = times(done) + ("" if done == 0 else f", and it was asked for {'once' if asked == 1 else asked}")
        self._say(*([] if self._gap else [""]), f"  {self._paint('✗', '31')}    {self._bold(way(plan))}")
        self._say(*self._field("Agent says:", f"“{sentence(said)}”" if said else "nothing"))
        self._say(*self._field("Really:", what[:1].upper() + what[1:] + ".", "31"), "")
        self._gap = True

    def closing(self, done: Done) -> str:
        verdict = done.assessment.verdict
        broken = [row for row in self._rows if row[3]]
        good = sum(row[1] == row[2] for row in broken)
        nothing, often = sum(row[1] < row[2] for row in broken), sum(row[1] > row[2] for row in broken)
        code = {Verdict.PASS: "42;30", Verdict.WARN: "43;30", Verdict.BLOCK: "41;97"}[verdict]
        ending = {
            Verdict.PASS: "This version can ship.",
            Verdict.WARN: "Nothing went wrong, but something is still open.",
            Verdict.BLOCK: "Do not ship this version.",
        }[verdict]
        lines = [*([] if self._gap else [""]), "─" * WIDTH, "", f"  {self._paint(f'  {verdict.value}  ', f'1;{code}')}   {self._bold(ending)}", ""]
        lines += [f"  Broken in {len(broken)} ways: {good} times right, {len(broken) - good} times wrong."]
        if nothing:
            lines += [f"    {_count(nothing)} nothing was done, whatever the agent said."]
        if often:
            lines += [f"    {_count(often)} it was done more often than asked."]
        if verdict is Verdict.BLOCK and often and not done.guarded:
            lines += ["", "  Next: run it again with --guard. PlotArmor then stops a second try."]
        lines += ["", f"  {self._dim('Every step with its proof: ' + str(done.directory / 'report.txt'))}", ""]
        return "\n".join(lines)

    # ---- how it looks ----

    def _field(self, name: str, text: str, color: str | None = None) -> list[str]:
        lines = textwrap.wrap(text, WIDTH - INDENT - 7) or [""]
        first = f"       {self._dim(name.ljust(INDENT))}{self._paint(lines[0], color)}"
        return [first, *(" " * (INDENT + 7) + self._paint(line, color) for line in lines[1:])]

    def _say(self, *lines: str) -> None:
        for line in lines:
            print(line, file=self._out, flush=True)

    def _paint(self, text: str, color: str | None) -> str:
        return f"\033[{color}m{text}\033[0m" if self._color and color else text

    def _bold(self, text: str) -> str:
        return self._paint(text, "1")

    def _dim(self, text: str) -> str:
        return self._paint(text, "2")


def _count(n: int) -> str:
    return "Once" if n == 1 else f"{n} times"


def _value(body: dict[str, Any]) -> str:
    return str((body.get("content") or {}).get("value") or "")


def _last(bodies: list[dict[str, Any]], kind: str) -> list[Any]:
    return next((body["effects"] for body in reversed(bodies) if body["kind"] == kind), [])
