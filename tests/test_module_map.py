"""Which part of PlotArmor may import which. docs/architecture.md says why.

A new directory needs a line here. If a lane needs an import that its line does not have, that is a
question for the coordinator, not an edit in passing.
"""

from __future__ import annotations

import ast
import sys
import unittest
from collections.abc import Iterator
from pathlib import Path

SOURCE = Path(__file__).parent.parent / "src" / "plotarmor"
BASE = {"canonical", "contract", "schema", "interfaces"}
REFEREE = {
    "canonical",
    "contract",
    "_common",
    "_actions",
    "_claims",
    "_toolcert",
    "engine",
    "fixtures",
    "server",
}
ENGINE = BASE | {"engine"}
DECISION = BASE | {"schema"}

MAY_IMPORT: dict[str, set[str]] = {
    "__init__": set(),  # it runs before every other module
    "canonical": set(),
    "contract": {"canonical", "_actions", "_common"},
    "schema": {"canonical", "contract"},
    "interfaces": {"canonical", "contract", "schema"},
    "chain": BASE,
    # The referee, with the temporary page and samples.
    "_common": REFEREE, "_actions": REFEREE, "_claims": REFEREE, "_toolcert": REFEREE, "engine": REFEREE,
    "fixtures": REFEREE, "server": REFEREE,
    # On the way to a tool.
    "shield": BASE | {"shield.rules"},
    "shield.rules": BASE,  # the decision table, which every store uses
    "faults": BASE,
    # `armor.check` hands the stored events to `review`, and loads it only then.
    "runtime": BASE | {"chain", "shield", "faults", "review", "runtime.payloads", "decision"},
    "runtime.payloads": BASE,  # what is never stored. An import keeps to the same rule
    # What a person reads about a run: the words for the checks, and the verdict with its reasons.
    "words": BASE,
    "decision": DECISION,
    "decision_review": ENGINE | {"decision", "receipts"},
    "review": ENGINE | {"runtime", "receipts", "words", "decision", "decision_review"},
    # Agents and fake systems. They must not know that PlotArmor exists.
    "sandbox": BASE,
    "models": BASE,
    "reference": {"models"},
    # A trial puts the way to a tool together itself: the raw subject has the faults and no recorder.
    "agents": BASE | {"runtime", "sandbox", "chain", "faults", "shield", "decision"},
    # What is concluded from the records.
    "stats": set(),
    "toolcert": BASE | {"chain", "faults", "runtime", "runtime.payloads"},
    # Repeats with and without a fault are counted by the same rule.
    "chaosbench": ENGINE | {"agents", "runtime", "stats", "faults", "stability"},
    "stability": ENGINE | {"agents", "runtime", "stats"},
    "receipts": ENGINE | {"judge"},
    "judge": BASE | {"models"},
    "economics": ENGINE | {"stats"},
    "passport": ENGINE | {"receipts", "economics", "runtime"},
    "certificate": BASE,
    "drift": BASE | {"stats"},
    # The outside.
    "adapters": BASE | {"runtime", "runtime.payloads"},
    "ingest": BASE | {"runtime.payloads"},
    "storage": BASE | {"shield.rules"},
    "client": BASE,
    # The runner hands each ledger to the graders, so it may import them. They may not import it.
    "bench": BASE | {"agents", "sandbox", "runtime", "reference", "models", "stats", "toolcert", "receipts", "bench.graders", "result_export"},
    "result_export": BASE | {"bench"},
    # Python runs bench/__init__.py before a grader, so it may not bring in the product either.
    "bench.__init__": BASE,
    "bench.graders": BASE,
}  # fmt: skip
# These put the parts together.
MAY_IMPORT_ANYTHING = {"cli", "service", "__main__"}
THIRD_PARTY = {"models", "certificate", "adapters", "ingest", "storage", "service", "client", "agents"}


def area(module: str) -> str:
    """The line of the map for a module path below plotarmor: the longest one that fits."""
    parts = module.split(".")
    for end in range(len(parts), 0, -1):
        if ".".join(parts[:end]) in MAY_IMPORT:
            return ".".join(parts[:end])
    return parts[0]


def imports(tree: ast.AST, package: list[str]) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            up = package[: len(package) - node.level + 1] if node.level else []
            base = ".".join([*up, *filter(None, [node.module])])
            if base == "plotarmor":
                yield from (f"plotarmor.{alias.name}" for alias in node.names)
            else:
                yield base


def problems(module: str, source: str, is_package: bool = False) -> list[str]:
    """What the module imports against the map. `module` is its path below plotarmor."""
    here, out = area(module), []
    if module == "bench" and is_package:
        here = "bench.__init__"
    if here not in MAY_IMPORT and here not in MAY_IMPORT_ANYTHING:
        return [f"{module}: {here} is not in the module map"]
    package = ["plotarmor", *module.split(".")][: None if is_package else -1]
    for name in imports(ast.parse(source), package):
        top, _, rest = name.partition(".")
        if top == "plotarmor":
            there = area(rest) if rest else here
            if here not in MAY_IMPORT_ANYTHING and there not in {here, "__version__"} | MAY_IMPORT[here]:
                out.append(f"{module} may not import {there}")
        elif top not in sys.stdlib_module_names and here not in THIRD_PARTY:
            out.append(f"{module} may not depend on {top}")
    return out


class ModuleMapTest(unittest.TestCase):
    def test_every_module_keeps_to_the_map(self) -> None:
        found: list[str] = []
        for path in sorted(SOURCE.rglob("*.py")):
            parts = list(path.relative_to(SOURCE).with_suffix("").parts)
            is_package = parts[-1] == "__init__" and len(parts) > 1
            module = ".".join(parts[:-1] if is_package else parts)
            found += problems(module, path.read_text(encoding="utf-8"), is_package)
        self.assertEqual(found, [])

    def test_the_test_notices_a_forbidden_import(self) -> None:
        cases = [
            ("bench.graders.state", "from plotarmor.shield import Shield", "may not import shield"),
            ("bench.graders.state", "from plotarmor.engine import check_run", "may not import engine"),
            ("shield.sqlite", "from ..runtime import Armor", "may not import runtime"),
            ("reference.agent", "import plotarmor.schema", "may not import schema"),
            ("shield.layer", "import psycopg", "may not depend on psycopg"),
            ("helpers", "", "not in the module map"),
        ]
        for module, source, message in cases:
            with self.subTest(module, source=source):
                self.assertIn(message, " ".join(problems(module, source)))
        for source in ("from plotarmor.bench.runner import run", "from .. import runner"):
            self.assertIn("may not import bench", " ".join(problems("bench.graders.state", source)))
        found = problems("bench", "from plotarmor.bench.runner import run", is_package=True)
        self.assertEqual(found, ["bench may not import bench"])
        self.assertEqual(problems("storage.actions", "from plotarmor.shield.rules import decide"), [])
        found = problems("storage.actions", "from plotarmor.shield import Shield")
        self.assertEqual(found, ["storage.actions may not import shield"])
        self.assertEqual(problems("shield.sqlite", "from .layer import x\nfrom plotarmor import schema"), [])


if __name__ == "__main__":
    unittest.main()
