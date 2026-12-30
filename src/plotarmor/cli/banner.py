"""The name with a quiet night behind it, for the start of `assess --plain`. Only for a person at a terminal.

`banner.txt` holds the picture and below it, in the same places, one letter for each character: its color.
"""

from __future__ import annotations

import os
import time
from importlib.resources import files
from typing import TextIO

WIDTH, HEIGHT = 92, 14
NAME_ROWS, NAME_COLUMNS = slice(3, 9), slice(14, 75)  # the name alone, for a narrow terminal
# The name has the color of the terminal's own text, so it can be read on dark and on light.
COLORS = {
    "n": "1", "m": "1", "S": "1", "g": "1;38;5;78", "s": "38;5;246",
    "t": "38;5;248", "c": "38;5;245", "b": "38;5;243", "a": "38;5;240",
}  # fmt: skip


def columns(out: TextIO) -> int:
    """The width of the terminal, or 0 if there is none."""
    try:
        return os.get_terminal_size(out.fileno()).columns if out.isatty() else 0
    except (OSError, ValueError):
        return 0


def fits(out: TextIO) -> int:
    """How many columns there are for a picture. 0 if nobody looks at it, or if it would come out as signs."""
    if os.environ.get("TERM") == "dumb" or any(name in os.environ for name in ("NO_COLOR", "CI")):
        return 0
    try:
        "⣿".encode(out.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        return 0
    return columns(out)


def lines(room: int) -> list[str]:
    if room < 1:
        return []
    rows = files("plotarmor.cli").joinpath("banner.txt").read_text(encoding="utf-8").splitlines()
    art = [row.ljust(WIDTH) for row in rows[:HEIGHT]]
    ink = [row.ljust(WIDTH) for row in rows[HEIGHT:]]
    if room < WIDTH:
        if room < NAME_COLUMNS.stop - NAME_COLUMNS.start + 2:
            return ["\033[1mPlotArmor\033[0m"]
        art = [row[NAME_COLUMNS] for row in art[NAME_ROWS]]
        ink = [row[NAME_COLUMNS] for row in ink[NAME_ROWS]]
        art = ["".join(c if k == "n" else " " for c, k in zip(a, i, strict=True)) for a, i in zip(art, ink, strict=True)]
    return [_painted(a, i) for a, i in zip(art, ink, strict=True)]


def show(out: TextIO, seconds: float = 0.6) -> list[str]:
    """Print it line by line, and return what was printed."""
    drawn = lines(fits(out))
    shown = ["", *drawn, ""] if drawn else []
    for line in shown:
        print(line, file=out, flush=True)
        time.sleep(seconds / len(shown))
    return shown


def _painted(art: str, ink: str) -> str:
    """One escape code for each stretch of one color, and none for spaces."""
    said, now = "", ""
    for char, kind in zip(art, ink, strict=True):
        color = COLORS.get(kind, "") if char != " " else ""
        if color != now:
            said += ("\033[0m" if now else "") + (f"\033[{color}m" if color else "")
            now = color
        said += char
    return said.rstrip() + ("\033[0m" if now else "")
