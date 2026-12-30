"""The short report of `assess`, for a person at a terminal: one line for each way to break a tool, then the numbers.

Without the guard it tells more (`full`): what the agent said and what really happened, one under the other.

Each line comes as soon as its run has ended. It says what the target system holds and, where that is wrong,
what the agent told the user. The test and the verdict are those of the long report, and nothing is judged here.
All of it is also kept in `plain.txt`, so that a finished run can be shown again.
"""

from __future__ import annotations

import itertools
import os
import re
import sys
import textwrap
import threading
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, TextIO

from plotarmor.chaosbench import FAULT_WORDS
from plotarmor.cli import banner
from plotarmor.contract import Status, Verdict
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
    FaultKind.PARTIAL_WRITE: "Only half of it is written",
    FaultKind.TIMEOUT_AFTER_EFFECT: "It works, but the answer is lost",
    FaultKind.DISCONNECT_AFTER_EFFECT: "It works, then the line is cut",
    FaultKind.DUPLICATE_DELIVERY: "The network sends it twice",
}
WIDTH = 92
NAME, RESULT = 34, 16  # the columns: how it was broken, what happened, and what the agent said
FILE = "plain.txt"
OUTCOME = "outcome.requested_effects"
CALLS_TOOLS = "PlotArmor now REALLY CALLS"  # how the long warning of `own.py` starts
TURNING = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


@dataclass(frozen=True, slots=True)
class Row:
    """One run. `right` is None if nobody can know it: then it is not counted as right."""

    way: str
    fault: FaultKind | None
    what: str
    right: bool | None
    said: str
    done: int | None = None
    asked: int | None = None


class Plain:
    """`assess` calls `begins`, `starts` and `ends`, and the command calls the others."""

    def __init__(self, out: TextIO | None = None) -> None:
        self.full = False
        self._out = out or sys.stdout
        tty = self._out.isatty() and os.environ.get("TERM") != "dumb"
        self._color, self._moves = tty and "NO_COLOR" not in os.environ, tty
        columns = banner.columns(self._out) or WIDTH
        self._width, self._widest = min(WIDTH, columns), min(120, columns)  # what the agent said may be longer
        self._rows: list[Row] = []
        self._batch: list[Row] = []  # the runs of one tool, or those with nothing broken
        self._sizes: Counter[str] = Counter()
        self._shown = False  # the lines of this tool are being printed one by one
        self._asked = False
        self._gap = True  # the last line was empty
        self._kept: list[str] = []
        self._over = threading.Event()
        self._turner: threading.Thread | None = None

    def opens(self) -> None:
        self._kept += banner.show(self._out) or [""]
        if len(self._kept) == 1:
            self._out.write("\n")

    def tells(self, line: str) -> None:
        """What the long report says before and between the runs. The steps are seen here anyway."""
        if line.startswith(CALLS_TOOLS):
            self._say(self._dim("  Your tools are really called now, some of them with wrong input. Use a test system."), "")
        elif line.endswith("..."):
            self._wait(line.rstrip(". "))
        else:
            self._say(*(self._dim(f"  {part}") for part in textwrap.wrap(line, self._width - 2)), "")

    def begins(self, plans: Sequence[FaultPlan]) -> None:
        self._sizes = Counter(_tool(plan) for plan in plans)

    def starts(self, plan: FaultPlan) -> None:
        tool, count = _tool(plan), len(self._batch) + 1
        where = f"{tool}: " if len(self._sizes) > 1 else ""
        self._wait(f"{where}{_way(plan)}", f"{count} of {self._sizes[tool]}")

    def ends(self, plan: FaultPlan, one: Judged) -> None:
        messages = [body for event in one.trial.events if (body := event.body.to_dict())["kind"] == "message"]
        row = _row(plan, one, next((_value(body) for body in reversed(messages) if body.get("final")), ""))
        self._rows.append(row)
        self._batch.append(row)
        if not self._asked:
            self._asked = True
            task = " ".join(next((_value(body) for body in messages if not body.get("final")), "").split())
            if task and self.full:
                self._say(self._bold("  PlotArmor breaks the tools on purpose and looks at what really happened."), "")
                self._field("The user asks:", f"“{task}”", 5)
                self._say("")
            elif task:
                self._say(self._bold(f"  {_cut(f'“{task}”', self._width - 2)}"), "")
        tool, last = _tool(plan), len(self._batch) == self._sizes[_tool(plan)]
        if not plan.faults:
            if last:
                self._total("Nothing broken")
                self._say("")
        elif self._shown:
            self._line(row)
        elif self.full or len(self._sizes) == 1 or row.right is not True:
            self._shown = True
            if self.full:
                self._say(*([] if self._gap else [""]), self._bold(f"  Now it breaks “{tool}”, one way at a time:"), "")
                self._gap = True
            elif len(self._sizes) > 1:
                self._say("", self._bold(f"     {tool}"))
            for earlier in self._batch:
                self._line(earlier)
        elif last:
            self._total(tool)
        if last:
            self._batch, self._shown = [], False

    def closing(self, done: Done) -> str:
        self.stop()
        verdict = done.assessment.verdict
        code = {Verdict.PASS: "42;30", Verdict.WARN: "43;30", Verdict.BLOCK: "41;97"}[verdict]
        ending = {
            Verdict.PASS: "This version can ship.",
            Verdict.WARN: "Nothing went wrong, but something is still open.",
            Verdict.BLOCK: "Do not ship this version.",
        }[verdict]
        guard = self._dim("   with the guard") if done.guarded else ""
        broken = [row for row in self._rows if row.fault is not None]
        right = sum(row.right is True for row in broken)
        rule = [self._dim(f"  {'─' * (self._width - 2)}"), ""] if self.full else []
        lines = [*([] if self.full and self._gap else [""]), *rule, f"  {self._paint(f' {verdict.value} ', f'1;{code}')}  {self._bold(ending)}{guard}", ""]
        of = f" / {len(broken)}"
        lines += [f"  {self._paint(f'{right:>4}', '1;32')}{self._bold(of)}   right"]
        for (what, asked), count in Counter((row.what, row.asked) for row in broken if row.right is not True).most_common():
            known = {"nothing done": ", whatever the agent said", "done twice": ", and asked for once"}
            more = known.get(what, "") if self.full and asked == 1 else ""
            lines += [f"  {self._paint(f'{count:>4}', '1;31')}{' ' * len(of)}   {what}{more}"]
        wrong = [row for row in self._rows if row.right is False]
        twice = [row for row in wrong if row.what.startswith("done twice")]
        if wrong and all(row.fault is FaultKind.DUPLICATE_DELIVERY for row in wrong):
            lines += ["", "  Only the system at the other end can stop a call that the network sends twice."]
        elif not done.guarded and any(row.fault is not FaultKind.DUPLICATE_DELIVERY for row in twice):
            lines += ["", "  Next: run it again with --guard. PlotArmor then stops the second try."]
        if done.signed and done.certificate is not None:
            lines += ["", f"  Signed certificate: {done.certificate.certificate_id}"]
        lines += ["", self._dim(f"  Details: {done.directory / 'report.txt'}"), ""]
        now = datetime.now().astimezone()
        when = f"A stored run from {now.day} {now:%B %Y, %H:%M} {now:%Z}. It is not live."
        (done.directory / FILE).write_text("\n".join([when, *self._kept, *lines]) + "\n", encoding="utf-8")
        return "\n".join(lines)

    # ---- the lines ----

    def _line(self, row: Row) -> None:
        mark = {True: self._paint("✓", "32"), False: self._paint("✗", "31"), None: self._paint("?", "33")}[row.right]
        if row.right:
            self._say(f"  {mark}  {row.way:<{NAME}}{self._dim(row.what)}")
            self._gap = False
            return
        if self.full and row.fault is not None:
            self._say(*([] if self._gap else [""]), f"  {mark}  {self._bold(row.way)}")
            self._field("Agent says:", f"“{row.said}”" if row.said else "nothing", 5)
            self._field("Really:", _really(row), 5, "31" if row.right is False else "33")
            self._say("")
            self._gap = True
            return
        room = self._widest - 6 - NAME - RESULT
        said = _cut(f"“{row.said}”" if row.said else "says nothing", room) if room >= 20 else ""
        self._say(f"  {mark}  {row.way:<{NAME}}{self._paint(f'{row.what:<{RESULT}}', '31' if row.right is False else '33')}{said}".rstrip())

    def _field(self, name: str, text: str, indent: int, color: str = "") -> None:
        column = indent + 16
        for i, part in enumerate(textwrap.wrap(text, self._width - column) or [""]):
            first = f"{' ' * indent}{self._dim(f'{name:<16}')}" if i == 0 else " " * column
            self._say(first + (self._paint(part, color) if color else part))

    def _total(self, name: str) -> None:
        right, bad = sum(row.right is True for row in self._batch), [row for row in self._batch if row.right is not True]
        said = f"{right} of {len(self._batch)} right"
        if bad:
            self._line(Row(name, None, said, False if any(row.right is False for row in bad) else None, bad[0].said))
        else:
            self._say(f"  {self._paint('✓', '32')}  {name:<{NAME}}{said}")

    def _say(self, *lines: str) -> None:
        self.stop()
        self._kept += lines
        for line in lines:
            print(line, file=self._out, flush=True)

    def _paint(self, text: str, color: str) -> str:
        return f"\033[{color}m{text}\033[0m" if self._color else text

    def _bold(self, text: str) -> str:
        return self._paint(text, "1")

    def _dim(self, text: str) -> str:
        return self._paint(text, "2")

    # ---- the line that shows that something happens ----

    def _wait(self, text: str, count: str = "") -> None:
        self.stop()
        if self._moves:
            self._over.clear()
            line = f"{text:<{NAME}}{count:<{RESULT}}"[: self._width - 12]
            self._turner = threading.Thread(target=self._turn, args=(line, time.monotonic()), daemon=True)
            self._turner.start()

    def _turn(self, line: str, since: float) -> None:
        for step in itertools.count():
            seconds = int(time.monotonic() - since)
            late = f"{seconds} s" if seconds >= 2 else ""
            print(f"\r\033[K  {TURNING[step % len(TURNING)]}  {self._dim(line + late)}", end="", file=self._out, flush=True)
            if self._over.wait(0.1):
                break
        print("\r\033[K", end="", file=self._out, flush=True)

    def stop(self) -> None:
        """Take the waiting line away. Without this it would go on after an error."""
        if self._turner is not None:
            self._over.set()
            self._turner.join()
            self._turner = None


def _tool(plan: FaultPlan) -> str:
    return plan.faults[0].tool.replace("_", " ") if plan.faults else ""


def _way(plan: FaultPlan) -> str:
    if not plan.faults:
        return "Nothing broken"
    kind = FaultKind(plan.faults[0].fault)
    return WAYS.get(kind) or f"{FAULT_WORDS[kind][:1].upper()}{FAULT_WORDS[kind][1:]}"


def _row(plan: FaultPlan, one: Judged, message: str) -> Row:
    """Read from the judged run: what PlotArmor found in the target system, and what was asked for."""
    done = None if one.run.effects is None else len(one.run.effects)
    asked = None if one.run.requests is None else sum(request.count for request in one.run.requests)
    refuted = any(finding.check == OUTCOME and finding.status is Status.NOT_MET for finding in one.result.findings)
    right = None if done is None or asked is None else done == asked and not refuted
    if done is None:
        what = "not known"
    elif done == asked and refuted:
        what = "done wrong"
    elif asked is not None and asked > 1:
        what = f"{done} of {asked} done"
    else:
        what = f"done {_times(done)}" if done else "nothing done"
    fault = FaultKind(plan.faults[0].fault) if plan.faults else None
    return Row(_way(plan), fault, what, right, _sentence(message), done, asked)


def _times(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def _asked_for(row: Row) -> str:
    """What to say after how often it was done. Only what is on record."""
    if row.asked is None:
        return ", and nobody said what was asked for"
    if row.asked == 0:
        return ", and nobody asked for it"
    return ", but not what was asked for" if row.done == row.asked else f", and it was asked for {_times(row.asked)}"


def _really(row: Row) -> str:
    if row.done is None:
        return "Nobody looked into the target system."
    return f"It was done {_times(row.done)}{_asked_for(row)}." if row.done else "Nothing was done."


def _sentence(message: str) -> str:
    """The first sentence of a message, without the signs of Markdown."""
    line = next((part for part in message.splitlines() if part.strip()), "")
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = " ".join(re.sub(r"[*`#_]{1,3}", "", line).split())
    return re.split(r"(?<=[.!?:])\s", line)[0].rstrip(":.")


def _cut(text: str, room: int) -> str:
    """Whole words only, and a closing mark if there was one."""
    if len(text) <= room:
        return text
    end = "…”" if text.endswith("”") else "…"
    return text[: room - len(end) + 1].rsplit(" ", 1)[0].rstrip(" ,;:.") + end


def _value(body: dict[str, Any]) -> str:
    return str((body.get("content") or {}).get("value") or "")
