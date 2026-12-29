"""`docker compose up` on this machine: Postgres and the service start, a key for the first project is
made, and an agent uses the service as the memory of its Shield.

It builds an image and runs two containers, so on a laptop it runs only when asked for:

    PLOTARMOR_TEST_COMPOSE=1 .venv/bin/python -m unittest tests.test_service_compose

In CI it always runs. The service gets a port that the system chose, and everything is removed afterwards:
containers, volumes and the image.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import unittest
from pathlib import Path
from typing import Any

from plotarmor.client import Client, HttpActionStore
from plotarmor.interfaces import WriteRefused
from plotarmor.runtime import Armor
from tests.runtime_support import MemoryEvents

ROOT = Path(__file__).parent.parent
ASKED = bool(os.environ.get("CI") or os.environ.get("PLOTARMOR_TEST_COMPOSE"))


@unittest.skipUnless(
    ASKED, "This test builds the image of the service and starts it with Docker. Set PLOTARMOR_TEST_COMPOSE=1"
)
class ComposeTest(unittest.TestCase):
    def compose(self, *args: str, timeout: int = 900) -> str:
        command = ["docker", "compose", "--project-name", self.project, "--file", str(ROOT / "compose.yaml")]
        done = subprocess.run(
            [*command, *args], env=self.environment, capture_output=True, text=True, timeout=timeout, check=False
        )
        self.assertEqual(done.returncode, 0, f"docker compose {' '.join(args)}\n{done.stdout}\n{done.stderr}")
        return done.stdout

    def client(self, key: str) -> Client:
        url = f"http://{self.compose('port', 'api', '8080').strip()}"
        self.assertTrue(url.startswith("http://127.0.0.1:"), "the service listens on this machine only")
        client = Client(url, key, timeout=10)
        self.addCleanup(client.close)
        return client

    def test_one_command_starts_postgres_and_the_service_with_a_key_for_the_first_project(self) -> None:
        self.project = f"plotarmor-test-{secrets.token_hex(4)}"
        self.environment = {**os.environ, "PLOTARMOR_PORT": "0"}  # a free port, not 8080
        self.addCleanup(self.compose, "down", "--volumes", "--rmi", "local", "--timeout", "5")
        self.compose("up", "--detach", "--build", "--wait", "--quiet-pull")

        self.compose(
            "exec", "-T", "api", "python", "-c",
            "import os, pathlib; url = pathlib.Path(os.environ['PLOTARMOR_DATABASE_URL_FILE']); "
            "assert url.is_file() and os.access(url, os.R_OK); "
            "assert list(url.parent.iterdir()) == [url]; "
            "assert not any(os.access('/secrets/' + file, os.R_OK) "
            "for file in ('admin_password', 'admin_url', 'service_password'))",
        )  # fmt: skip

        said = self.compose("logs", "--no-log-prefix", "setup").splitlines()
        self.assertIn("migrated: 0001_first", said)
        keys = [line for line in said if line.startswith("pa_")]
        self.assertEqual(len(keys), 1, "the key of the first project is shown once")
        client = self.client(keys[0])
        self.assertEqual((client.org_id, client.project_id), ("local", "default"))
        self.assertEqual(client.get("/healthz"), {"status": "ok"})
        self.assertEqual(client.get("/v1/passports"), {"records": [], "next_cursor": None})

        # An agent in guard mode: one refund, however often it tries, also after the service starts again.
        refunds: list[dict[str, Any]] = []

        def create_refund(order_id: str, amount: int) -> dict[str, Any]:
            refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id, "amount": amount})
            return dict(refunds[-1])

        def agent(client: Client) -> Any:
            armor = Armor(
                "refund-agent", "1", mode="guard", organization=client.org_id, project=client.project_id,
                events=MemoryEvents(), actions=HttpActionStore(client), store_timeout=10,
            )  # fmt: skip
            refund = armor.tool(
                create_refund, side_effect="irreversible", identity_fields="order_id", content_fields="amount",
                effect_id_field="refund_id", timeout_ms=1_000,
            )  # fmt: skip
            return armor, refund

        armor, refund = agent(client)
        with armor.run(task_id="ticket-1"):
            first = refund(order_id="order-1", amount=50)
        self.compose("restart", "--timeout", "5", "api")
        self.compose("up", "--detach", "--wait")  # until it is healthy again, and with no second key
        # Docker gives a container that starts again another free port. A fixed port would stay.
        armor, refund = agent(self.client(keys[0]))
        with armor.run(task_id="ticket-1"):
            self.assertEqual(refund(order_id="order-1", amount=50), first)
            with self.assertRaises(WriteRefused):
                refund(order_id="order-1", amount=40)
        self.assertEqual(len(refunds), 1)
        again = self.compose("run", "--rm", "--no-deps", "setup").splitlines()
        self.assertIn("The project default of local has a key already. None was made.", again)
        self.assertEqual([line for line in again if line.startswith("pa_")], [])
        logs = self.compose("logs", "api", "db")
        self.assertNotIn(keys[0], logs)


if __name__ == "__main__":
    unittest.main()
