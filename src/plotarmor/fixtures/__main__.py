"""Write each sample to a JSON file: python -m plotarmor.fixtures [DIRECTORY]"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from plotarmor.fixtures import SAMPLES, load_sample


def render(name: str) -> str:
    return json.dumps(load_sample(name).to_dict(), indent=2) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) > 1:
        print("usage: python -m plotarmor.fixtures [DIRECTORY]", file=sys.stderr)
        return 2
    directory = Path(argv[0] if argv else "examples")
    if not directory.is_dir():
        print(f"{directory} is not a directory", file=sys.stderr)
        return 2
    for name in SAMPLES:
        path = directory / f"{name}.json"
        path.write_text(render(name), encoding="utf-8")
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
