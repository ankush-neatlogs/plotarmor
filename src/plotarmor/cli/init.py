"""`plotarmor init`: a file with an agent and its tools that `plotarmor assess` can run as it is."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

from plotarmor.cli.demo import command

DEFAULT = "plotarmor_agent.py"


class CannotInit(Exception):
    """Nothing was written. The message says why and what to do."""


def main(file: str) -> int:
    path = Path(file)
    if path.suffix != ".py" or not path.stem.isidentifier():
        raise CannotInit(f"{file}: give the name of a Python file, such as {DEFAULT}")
    text = files("plotarmor.cli").joinpath("starter.txt").read_text(encoding="utf-8").replace("FILE", path.name)
    try:
        with path.open("x", encoding="utf-8") as out:  # never over a file that is there
            out.write(text)
    except FileExistsError:
        raise CannotInit(f"{file} is there already, and nothing was changed. Give another name") from None
    print(f"""Wrote {file}: a made-up agent with two tools. It works as it is, on made-up data.

1. See it fail:        {command()} assess {file}
2. See it protected:   {command()} assess {file} --guard
3. Put your own agent and tools in place of the five parts in the file, and run it again after each one.

PlotArmor really calls the tools in the file, many times. Use a test system, never the real one.""")
    return 0
