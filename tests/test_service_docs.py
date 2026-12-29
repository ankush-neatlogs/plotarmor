"""The example in docs/service.md runs against the service and prints what the page says."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.service_support import ROOT, ServiceCase

PAGE = ROOT / "docs" / "service.md"


class ExampleTest(ServiceCase):
    def test_prints_what_the_page_says(self) -> None:
        found = re.findall(r"```(python|text)\n(.*?)```", PAGE.read_text(encoding="utf-8"), re.DOTALL)
        blocks = dict(reversed(found))  # the first of each kind
        environment = {**os.environ, "PLOTARMOR_URL": self.url, "PLOTARMOR_KEY": self.key("local", "default")}
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "try_service.py").write_text(blocks["python"], encoding="utf-8")
            first, second = (
                subprocess.run(
                    [sys.executable, "try_service.py"],
                    cwd=folder,
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )  # fmt: skip
                for _ in range(2)
            )
        self.assertEqual((first.stdout, first.stderr), (blocks["text"], ""))
        # Started again, the agent gets the first answer for both tries, and makes no refund.
        answer = ast.literal_eval(blocks["text"].splitlines()[1].removeprefix("try 2 gets "))
        tries, count = second.stdout.splitlines()[:2], second.stdout.splitlines()[2]
        self.assertEqual([ast.literal_eval(line.split(" gets ")[1]) for line in tries], [answer, answer])
        self.assertEqual((count, second.stderr), ("0 refund", ""))
        # Both runs are in the service, with all their events.
        status, page = self.call("GET", "/v1/passports", self.key("local", "default"))
        self.assertEqual((status, len(page["records"])), (200, 2))

    def test_the_page_names_the_addresses_that_the_service_has(self) -> None:
        from plotarmor.service import create_app

        page = PAGE.read_text(encoding="utf-8")
        for route in create_app(self.pool).routes:
            path = getattr(route, "path", "").replace("{run_id:path}", "{id}")
            name = path.rsplit("/", 1)[-1] if "{id}" in path else path
            self.assertIn(name.removeprefix("/v1/actions"), page, path)


if __name__ == "__main__":
    unittest.main()
