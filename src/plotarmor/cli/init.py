"""`plotarmor init`: a file with an agent and its tools that `plotarmor assess` can run as it is."""

from __future__ import annotations

import os
import sys
from importlib.resources import files
from importlib.util import find_spec
from pathlib import Path

from plotarmor.cli.demo import command

DEFAULT = "plotarmor_agent.py"


class CannotInit(Exception):
    """Nothing was written. The message says why and what to do."""


def main(file: str) -> int:
    path = Path(file)
    if path.suffix != ".py" or not path.stem.isidentifier():
        raise CannotInit(f"{file}: give the name of a Python file, such as {DEFAULT}")
    there = CannotInit(f"{file} is there already, and nothing was changed. Give another name")
    if os.path.lexists(path):
        raise there
    if _is_taken(path.stem):
        raise CannotInit(f"{file} would hide the module {path.stem} that Python or PlotArmor needs. Give another name")
    text = files("plotarmor.cli").joinpath("starter.txt").read_text(encoding="utf-8").replace("FILE", path.name)
    try:
        with path.open("x", encoding="utf-8") as out:  # never over a file that is there
            out.write(text)
    except FileExistsError:
        raise there from None
    print(f"""Wrote {file}: a made-up agent with two tools. It works as it is, on made-up data.

1. See it fail:        {command()} assess {file}
2. See it protected:   {command()} assess {file} --guard
3. Put your own in. First part 1 alone: from then on PlotArmor calls nothing until you say yes in part 5.
   Then parts 2 to 5 together, because they use each other's names. Run it again.
4. In production:      {command()} drift says if what runs is what was tested. The file shows how.

PlotArmor really calls the tools in the file, many times. Use a test system, never the real one.""")
    return 0


def _is_taken(name: str) -> bool:
    """A file beside your program comes before every installed module of its name."""
    try:
        return name in sys.stdlib_module_names or find_spec(name) is not None
    except ValueError:  # such as __main__
        return True
