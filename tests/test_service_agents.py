"""Two agents on two machines retry the same refund, with the service as their shared memory.

Each agent is a process of its own, with its own `Armor` in guard mode and its own local events. All
they share is the service, over HTTP, and the target system.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from plotarmor.storage import create_key
from tests.service_support import ROOT, ServiceCase, ServiceProcess


class TwoAgentsTest(ServiceCase):
    def setUp(self) -> None:
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.agents: list[subprocess.Popen[str]] = []

    def start(self, url: str, key: str, **settings: Any) -> None:
        start_at = time.time() + 1.0  # both begin at the same moment, once Python has started
        for name in ("a", "b"):
            given = {"url": url, "folder": str(self.folder), "name": name, "start_at": start_at, **settings}
            agent = subprocess.Popen(
                [sys.executable, "-m", "tests.service_agent", json.dumps(given)],
                cwd=ROOT, env={**os.environ, "PLOTARMOR_KEY": key}, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,  # the log of the Shield, shown if it fails
            )  # fmt: skip
            self.agents.append(agent)
            self.addCleanup(_end, agent)

    def answers(self) -> list[dict[str, Any]]:
        found = []
        for agent in self.agents:
            said, log = agent.communicate(timeout=120)
            self.assertEqual(agent.returncode, 0, log)
            found.append(json.loads(said.splitlines()[-1]))
        return found

    def refunds(self) -> list[dict[str, Any]]:
        ledger = self.folder / "ledger.jsonl"
        return [json.loads(line) for line in ledger.read_text().splitlines()] if ledger.exists() else []

    def test_two_agents_that_lose_the_answer_and_retry_make_one_refund(self) -> None:
        self.start(self.url, self.key())
        first, second = self.answers()
        refunds = self.refunds()
        self.assertEqual(len(refunds), 1, refunds)
        self.assertEqual((first["answer"], second["answer"]), (refunds[0], refunds[0]))
        # One of them made the refund and lost its answer. Neither was refused.
        tries = sorted(first["tries"] + second["tries"])
        self.assertEqual(tries, ["timeout"])

    def test_the_same_with_the_service_killed_and_started_again_in_the_middle(self) -> None:
        service = ServiceProcess(self.service_url)
        self.addCleanup(service.kill)
        key = create_key(self.pool, "org-1", "project-1", ["ingest"])[0]
        self.start(service.start(), key, hold=True)
        deadline = time.monotonic() + 60
        while not self.refunds():  # the refund is made, and its answer is on the way
            self.assertLess(time.monotonic(), deadline, "no agent made the refund")
            time.sleep(0.02)
        service.kill()
        (self.folder / "go").touch()
        time.sleep(1.0)  # both agents now ask a service that is not there
        service.start()
        first, second = self.answers()
        refunds = self.refunds()
        self.assertEqual(len(refunds), 1, refunds)
        self.assertEqual((first["answer"], second["answer"]), (refunds[0], refunds[0]))
        tries = first["tries"] + second["tries"]
        self.assertEqual(tries.count("timeout"), 1)
        self.assertIn("shield_failed", tries)  # while the service was down, a write was refused, not made
        self.assertEqual(set(tries), {"timeout", "shield_failed"})


def _end(agent: subprocess.Popen[str]) -> None:
    if agent.poll() is None:
        agent.kill()
    agent.wait(10)
    for pipe in (agent.stdout, agent.stderr):
        if pipe is not None:
            pipe.close()


if __name__ == "__main__":
    unittest.main()
