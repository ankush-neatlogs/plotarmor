"""The guides of the docs pack: their examples run, and their references match the code."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.service_support import ServiceCase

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

    def test_the_documented_exit_codes_match_the_commands(self) -> None:
        page = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
        self.assertIn("Exit codes: 0 for PASS and WARN, 1 for BLOCK, 2 when the run cannot be checked.", page)
        cases = [
            (["check", "--sample", "refund-recovered"], 0, "PASS"),
            (["check", "--sample", "refund-duplicate"], 1, "BLOCK"),
            (["check", "--sample", "no-such-sample"], 2, None),
        ]
        for args, expected, verdict in cases:
            with self.subTest(command=" ".join(args)):
                done = subprocess.run(
                    [sys.executable, "-m", "plotarmor", *args],
                    cwd=ROOT, capture_output=True, text=True, timeout=60, check=False,
                )  # fmt: skip
                self.assertEqual(done.returncode, expected, done.stderr)
                if verdict is not None:
                    self.assertEqual(json.loads(done.stdout)["verdict"], verdict)
                else:
                    self.assertIn("no such sample", done.stderr)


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


class ReceiptsAnswerTest(ServiceCase):
    def test_the_receipts_answer_matches_the_documented_row(self) -> None:
        key = self.key()
        run = self.refund_run()
        status, answer = self.call("GET", f"/v1/runs/{run}/receipts", key)
        self.assertEqual((status, answer), (200, {"records": [], "next_cursor": None}))
        page = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
        self.assertIn('`200 {"records": [], "next_cursor": null}`', page)


class RunbookTest(unittest.TestCase):
    def test_settings_services_commands_and_sql_come_from_the_code(self) -> None:
        page = (ROOT / "docs" / "runbook.md").read_text(encoding="utf-8")
        compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        source = "\n".join(
            (ROOT / path).read_text(encoding="utf-8")
            for path in (
                "src/plotarmor/service/__main__.py",
                "src/plotarmor/service/observe.py",
                "docs/service.md",
                "docs/observability.md",
            )
        )
        known_settings = set(re.findall(r"\b(?:PLOTARMOR|OTEL)_[A-Z0-9_]+\b", compose + source))
        used_settings = set(re.findall(r"\b(?:PLOTARMOR|OTEL)_[A-Z0-9_]+\b", page))
        self.assertEqual(sorted(used_settings - known_settings), [], "the runbook names a setting that the code does not read")
        services = set(re.findall(r"(?m)^  ([a-z_]+):\n    (?:image|build):", compose))
        self.assertEqual(services, {"secrets", "db", "setup", "api"})
        shell = "\n".join(re.findall(r"```sh\n(.*?)```", page, re.DOTALL))
        for line in shell.splitlines():
            words = line.strip().split()
            if words[:2] != ["docker", "compose"]:
                continue
            after = words[2:]
            command = after[0] if after else ""
            if command in ("run", "logs", "stop", "start", "exec"):
                found = [word for word in after[1:] if not word.startswith("-")]
                self.assertTrue(found, line)
                self.assertIn(found[0], services, line)
                if command == "run" and found[0] == "setup" and len(found) > 1:
                    self.assertIn(found[1], {"create-key", "migrate"}, line)
        from plotarmor.service.app import create_app

        class Stub:
            def connections(self) -> dict[str, int]:
                return {"idle": 0, "used": 0, "waiting": 0}

        create_app(Stub)
        for command in ("serve", "migrate", "create-key", "setup"):
            self.assertIn(command, page)
        for option in ("--to", "--organization", "--project", "--scopes", "--label", "--host", "--port", "--log-level"):
            self.assertIn(option, page)
        from plotarmor.storage.migrations import migrations

        for name in re.findall(r"`(\d{4}_[a-z0-9_]+)`", page):
            self.assertIn(name, {item.name for item in migrations()})
        observable = (ROOT / "docs" / "observability.md").read_text(encoding="utf-8")
        query = re.findall(r"```sql\n(.*?)```", observable, re.DOTALL)[0]
        for line in query.splitlines():
            self.assertIn(line.strip(), page)

    def test_the_python_decision_uses_real_names(self) -> None:
        page = (ROOT / "docs" / "runbook.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```python\n(.*?)```", page, re.DOTALL)
        self.assertEqual(len(blocks), 1)
        import textwrap

        tree = ast.parse(textwrap.dedent(blocks[0]))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("plotarmor"):
                module = __import__(node.module, fromlist=[name.name for name in node.names])
                for name in node.names:
                    self.assertTrue(hasattr(module, name.name), f"{node.module} has no {name.name}")
        self.assertIn("settle(", blocks[0])


class SdkDocTest(unittest.TestCase):
    def test_the_python_example_runs_and_prints_what_the_page_says(self) -> None:
        page = (ROOT / "docs" / "sdk.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```(python|ts|text)\n(.*?)```", page, re.DOTALL)
        python = [body for kind, body in blocks if kind == "python"]
        shown = [body for kind, body in blocks if kind == "text"]
        self.assertEqual((len(python), len(shown)), (2, 2))
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "try_python_client.py").write_text(python[0], encoding="utf-8")
            done = subprocess.run(
                [sys.executable, "try_python_client.py"], cwd=folder, capture_output=True, text=True,
                timeout=120, check=False,
            )  # fmt: skip
        self.assertEqual((done.stdout, done.stderr), (shown[0], ""))

    def test_the_typescript_example_records_and_python_gives_the_verdict(self) -> None:
        import os
        import shutil

        page = (ROOT / "docs" / "sdk.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```(python|ts|text)\n(.*?)```", page, re.DOTALL)
        python = [body for kind, body in blocks if kind == "python"]
        ts = [body for kind, body in blocks if kind == "ts"][0]
        shown = [body for kind, body in blocks if kind == "text"][1]
        # The block is the one that sdk/typescript/tests/readme.test.ts runs in the TypeScript job.
        readme = (ROOT / "sdk" / "typescript" / "README.md").read_text(encoding="utf-8")
        self.assertEqual(ts, re.findall(r"```ts\n(.*?)```", readme, re.DOTALL)[0])
        node = shutil.which("node")
        if node is None:
            return
        version = subprocess.run([node, "--version"], capture_output=True, text=True, check=False).stdout.strip()
        parts = [int(part) for part in version.removeprefix("v").split(".")[:2]]
        if parts < [22, 6]:
            return
        flags = [] if parts >= [22, 18] else ["--experimental-strip-types"]
        with tempfile.TemporaryDirectory() as folder:
            os.symlink(ROOT / "sdk", Path(folder) / "sdk")
            local = ts.replace('"@plotarmor/client"', '"./sdk/typescript/src/index.ts"')
            Path(folder, "agent.mts").write_text(local, encoding="utf-8")
            Path(folder, "check_ts.py").write_text(python[1], encoding="utf-8")
            ran = subprocess.run(
                [node, *flags, "agent.mts"], cwd=folder, capture_output=True, text=True, timeout=120, check=False
            )  # fmt: skip
            self.assertEqual((ran.stdout, ran.stderr), ("", ""))
            checked = subprocess.run(
                [sys.executable, "check_ts.py"], cwd=folder, capture_output=True, text=True, timeout=120,
                check=False,
            )  # fmt: skip
        self.assertEqual((checked.stdout, checked.stderr), (shown, ""))


class PagesLinkedTest(unittest.TestCase):
    def test_readme_links_the_new_pages(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for target in ("docs/passport.md", "docs/reference.md", "docs/runbook.md", "docs/sdk.md", "CHANGELOG.md"):
            self.assertIn(f"]({target})", readme)
            self.assertTrue((ROOT / target).is_file(), target)

    def test_every_local_link_goes_somewhere(self) -> None:
        for page in ("README.md", "CHANGELOG.md", "docs/passport.md", "docs/reference.md", "docs/runbook.md", "docs/sdk.md"):
            text = (ROOT / page).read_text(encoding="utf-8")
            for target, anchor in re.findall(r"\]\((?!https?:)([^)#]*)(?:#([^)]*))?\)", text):
                file = (ROOT / page).parent / target if target else ROOT / page
                with self.subTest(page, link=target, anchor=anchor):
                    self.assertTrue(file.exists(), f"{page}: {target}")
                    if anchor:
                        titles = re.findall(r"^#+ (.+)$", file.read_text(encoding="utf-8"), re.MULTILINE)
                        ids = [re.sub(r"[^\w -]", "", title).lower().replace(" ", "-") for title in titles]
                        self.assertIn(anchor, ids)


if __name__ == "__main__":
    unittest.main()
