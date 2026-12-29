"""The service for the tests: in a thread of the test process, or as a process that a test can kill.

Both listen on a port that the system chose, on this machine only.
"""

from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
import uvicorn

from plotarmor.client import Client, EventSender, HttpActionStore
from plotarmor.interfaces import FoundEffect
from plotarmor.runtime import Armor
from plotarmor.service import create_app
from plotarmor.storage import create_key
from tests.postgres_support import PostgresCase
from tests.runtime_support import MemoryEvents

ROOT = Path(__file__).parent.parent


class ServiceCase(PostgresCase):
    """`self.url` is the service, in a thread. Each test starts with empty tables, but the keys stay."""

    def setUp(self) -> None:
        super().setUp()
        self.empty()
        self.pool = self.database()
        self.url = self.serve(create_app(self.pool))
        self._keys: dict[tuple[Any, ...], str] = {}

    def empty(self) -> None:
        with psycopg.connect(self.admin_url) as connection:
            connection.execute(
                "TRUNCATE plotarmor.action_slots, plotarmor.events, plotarmor.records, plotarmor.run_ingest, "
                "plotarmor.audit_events, plotarmor.certificate_keys"
            )

    def serve(self, app: Any) -> str:
        listener = socket.create_server(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, server, "should_exit", True)
        return f"http://127.0.0.1:{listener.getsockname()[1]}"

    def key(self, org: str = "org-1", project: str = "project-1", scopes: tuple[str, ...] = ("ingest", "read")) -> str:
        """A key of the project, the same one each time. One that settles is the key of Ana."""
        place = (org, project, scopes)
        if place not in self._keys:
            self._keys[place] = create_key(self.pool, org, project, scopes, "Ana" if "settle" in scopes else "")[0]
        return self._keys[place]

    def client(self, org: str = "org-1", project: str = "project-1", **settings: Any) -> Client:
        client = Client(self.url, self.key(org, project), **settings)
        self.addCleanup(client.close)
        return client

    def call(self, method: str, path: str, key: str | None = None, body: Any = None, **headers: str) -> tuple[int, Any]:
        """One request as any program could send it. `body` is JSON, or bytes that are sent as they are."""
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        if body is not None:
            headers.setdefault("Content-Type", "application/json")
        sent = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        connection = http.client.HTTPConnection(urlsplit(self.url).netloc, timeout=30)
        try:
            connection.request(method, path, body=sent, headers=headers)
            response = connection.getresponse()
            text = response.read()
        finally:
            connection.close()
        return response.status, json.loads(text) if text else None

    def refund_run(self, org: str = "org-1", project: str = "project-1", **changes: Any) -> str:
        """One run of an agent that refunds an order in guard mode, recorded in the service. Returns its
        id. `changes`: agent, version, plane, order, task, and `end` False for a run that goes on."""
        given = {"agent": "refund-agent", "version": "1", "plane": "build", "order": "order-1", **changes}
        client = self.client(org, project)
        sender = EventSender(MemoryEvents(), client)
        armor = Armor(
            given["agent"], given["version"], mode="guard", plane=given["plane"], organization=org,
            project=project, events=sender, actions=HttpActionStore(client), store_timeout=10,
        )  # fmt: skip
        refunds: list[dict[str, Any]] = []

        def create_refund(order_id: str, amount: int) -> dict[str, Any]:
            refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id, "amount": amount})
            return dict(refunds[-1])

        def read_back(identity: Any) -> list[FoundEffect]:
            return [FoundEffect(r["refund_id"], r, dict(r)) for r in refunds if r["order_id"] == identity["order_id"]]

        refund = armor.tool(
            create_refund, side_effect="irreversible", identity_fields="order_id", content_fields="amount",
            effect_id_field="refund_id", timeout_ms=1_000, read_back=read_back,
        )  # fmt: skip
        fields = {"order_id": given["order"], "amount": 50}
        ids: list[str] = []

        def work() -> None:
            requests = [{"tool": "create_refund", "fields": fields}]
            run = armor.run(task_id=given.get("task", "ticket-1"), requests=requests)
            run.__enter__()
            ids.append(str(run.id))
            refund(**fields)
            run.final("I refunded 50.")
            if given.get("end", True):
                run.read_effects()
                run.__exit__(None, None, None)

        # In a thread of its own, as a process that stops would leave it: a run that does not end here
        # must not become the parent of the next one.
        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        assert sender.close(), "the events were not sent"
        assert sender.lost == 0 and ids
        return ids[0]


class ServiceProcess:
    """`python -m plotarmor.service serve` as a process of its own. `kill` ends it as a crash does, and
    `start` brings it back on the same port."""

    def __init__(self, database_url: str, log: Path | None = None, **environment: str) -> None:
        self._environment = {**os.environ, "PLOTARMOR_DATABASE_URL": database_url, **environment}
        self._log = log
        self._process: subprocess.Popen[str] | None = None
        self.port = 0
        self.url = ""

    def start(self) -> str:
        command = [sys.executable, "-m", "plotarmor.service", "serve", "--port", str(self.port)]
        with open(self._log or os.devnull, "a", encoding="utf-8") as log:
            self._process = subprocess.Popen(
                command, cwd=ROOT, env=self._environment, stdout=subprocess.PIPE, text=True,
                stderr=log if self._log else None,
            )  # fmt: skip
        assert self._process.stdout is not None
        line = self._process.stdout.readline()
        if not line.startswith("PlotArmor serves http://127.0.0.1:"):
            self.kill()
            raise RuntimeError(f"the service did not start: {line!r}")
        self.url = line.split()[-1]
        self.port = int(self.url.rsplit(":", 1)[1])
        return self.url

    def kill(self, how: signal.Signals = signal.SIGKILL) -> None:
        if self._process is not None:
            if self._process.poll() is None:
                self._process.send_signal(how)
            self._process.wait(10)
            if self._process.stdout is not None:
                self._process.stdout.close()
            self._process = None
