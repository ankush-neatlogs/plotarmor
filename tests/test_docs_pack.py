"""The guides of the docs pack: their examples run, and their references match the code."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent


def run_example(page: str, filename: str) -> tuple[str, str]:
    """Run the first Python block of a page as the named file, and return stdout and stderr."""
    found = re.findall(r"```(python|text)\n(.*?)```", (ROOT / page).read_text(encoding="utf-8"), re.DOTALL)
    blocks = dict(reversed(found))  # the first of each kind
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, filename).write_text(blocks["python"], encoding="utf-8")
        done = subprocess.run(
            [sys.executable, filename], cwd=folder, capture_output=True, text=True, timeout=120, check=False
        )
    return done.stdout, done.stderr


def headings(text: str, start: str, end: str) -> dict[str, str]:
    """The level-3 sections between two level-2 headings."""
    part = text.split(start, 1)[1].split(end, 1)[0]
    found = list(re.finditer(r"(?m)^### (.+)\n", part))
    out = {}
    for number, match in enumerate(found):
        stop = found[number + 1].start() if number + 1 < len(found) else len(part)
        out[match.group(1).strip()] = part[match.end() : stop]
    return out


class PassportDocTest(unittest.TestCase):
    def test_the_example_runs_and_prints_what_the_page_says(self) -> None:
        text = (ROOT / "docs" / "passport.md").read_text(encoding="utf-8")
        shown = re.findall(r"```text\n(.*?)```", text, re.DOTALL)[0]
        stdout, stderr = run_example("docs/passport.md", "try_passport.py")
        self.assertEqual((stdout, stderr), (shown, ""))


class ReferenceCommandsTest(unittest.TestCase):
    def check_parser(self, sections: dict[str, str], name: str, parser: object) -> None:
        from argparse import Action

        self.assertIn(name, sections, f"the page does not document command {name!r}")
        text = sections[name]
        actions: list[Action] = getattr(parser, "_actions")
        for action in actions:
            if action.option_strings:
                for option in action.option_strings:
                    if option in ("-h", "--help"):
                        continue
                    self.assertIn(option, text, f"command {name} does not list {option}")
            elif action.metavar is not None or action.dest not in ("command",):
                self.assertIn(str(action.metavar or action.dest), text, f"command {name} does not list {action.dest}")
        epilog = getattr(parser, "epilog", None)
        if epilog and epilog.startswith("Exit codes:"):
            self.assertIn(epilog, text, f"command {name} does not state its exit codes")
        else:
            self.assertIn("Exit codes:", text, f"command {name} does not state its exit codes")

    def test_the_page_lists_every_command_and_option(self) -> None:
        from plotarmor.bench import command as bench_command
        from plotarmor.cli import _parser

        page = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
        sections = headings(page, "## Commands", "## Service addresses")
        top = _parser()
        commands = next(action.choices for action in top._actions if action.choices)
        expected = set(commands)
        bench_parser = bench_command._parser()
        bench_commands = next(action.choices for action in bench_parser._actions if action.choices)
        expected |= {f"bench {name}" for name in bench_commands}
        for name, parser in commands.items():
            if name == "bench":
                self.assertIn("bench", sections, "the page does not document command 'bench'")
                self.assertIn(bench_parser.epilog, sections["bench"])
                continue
            self.check_parser(sections, name, parser)
        for name, parser in bench_commands.items():
            self.check_parser(sections, f"bench {name}", parser)
        missing, extra = sorted(expected - set(sections)), sorted(set(sections) - expected)
        self.assertEqual(
            (missing, extra),
            ([], []),
            f"command headings differ from the code. Missing from the page: {missing}. Not in the code: {extra}",
        )


class ReferenceAddressesTest(unittest.TestCase):
    def routes(self) -> tuple[list[tuple[str, str, set[str], list[str], str]], dict[str, list[str]]]:
        from plotarmor.service.app import create_app

        class Stub:
            def connections(self) -> dict[str, int]:
                return {"idle": 0, "used": 0, "waiting": 0}

        app = create_app(Stub())
        found = []
        for route in app.routes:
            dependant = getattr(route, "dependant", None)
            if dependant is None:
                continue
            scopes: set[str] = set()
            for dependency in dependant.dependencies:
                for cell in getattr(dependency.call, "__closure__", None) or ():
                    value = cell.cell_contents
                    if isinstance(value, tuple) and all(isinstance(item, str) for item in value):
                        scopes.update(value)
            path = route.path.replace("{run_id:path}", "{id}")
            for method in sorted(route.methods):
                found.append(
                    (method, path, scopes, [item.name for item in dependant.query_params], route.endpoint.__name__)
                )
        source = ast.parse((ROOT / "src" / "plotarmor" / "service" / "app.py").read_text(encoding="utf-8"))
        bodies: dict[str, list[str]] = {}
        for node in ast.walk(source):
            if not isinstance(node, ast.FunctionDef):
                continue
            for call in ast.walk(node):
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Name)
                    and call.func.id == "read"
                    and len(call.args) >= 2
                    and isinstance(call.args[1], ast.Dict)
                ):
                    bodies[node.name] = [ast.literal_eval(key).removesuffix("?") for key in call.args[1].keys]
        return found, bodies

    def test_the_page_lists_every_address_with_scope_body_and_query(self) -> None:
        page = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
        sections = headings(page, "## Service addresses", "Owner:")
        routes, bodies = self.routes()
        expected = {f"{method} {path}": (scopes, query, endpoint) for method, path, scopes, query, endpoint in routes}
        missing, extra = sorted(set(expected) - set(sections)), sorted(set(sections) - set(expected))
        self.assertEqual(
            (missing, extra),
            ([], []),
            f"address headings differ from the code. Missing from the page: {missing}. Not in the code: {extra}",
        )
        for heading, (scopes, query, endpoint) in expected.items():
            text = sections[heading]
            method, path = heading.split(" ", 1)
            if path == "/healthz":
                self.assertIn("no key", text, heading)
            elif path == "/v1/key":
                self.assertIn("any valid key", text, heading)
            else:
                self.assertTrue(scopes, heading)
                for scope in scopes:
                    self.assertIn(scope, text, f"{heading} does not name the scope {scope}")
            for name in query:
                self.assertIn(name, text, f"{heading} does not name the query parameter {name}")
            for field in bodies.get(endpoint, []):
                self.assertIn(field, text, f"{heading} does not name the body field {field}")


if __name__ == "__main__":
    unittest.main()
