"""The service for the tests: in a thread of the test process, or as a process that a test can kill.

Both listen on a port that the system chose, on this machine only.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import psycopg
import uvicorn

from plotarmor.client import Client
from plotarmor.service import create_app
from plotarmor.storage import create_key
from tests.postgres_support import PostgresCase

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
            connection.execute("TRUNCATE plotarmor.action_slots, plotarmor.events, plotarmor.records")

    def serve(self, app: Any) -> str:
        listener = socket.create_server(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, server, "should_exit", True)
        return f"http://127.0.0.1:{listener.getsockname()[1]}"

    def key(self, org: str = "org-1", project: str = "project-1", scopes: tuple[str, ...] = ("ingest", "read")) -> str:
        """A key of the project, the same one each time."""
        place = (org, project, scopes)
        if place not in self._keys:
            self._keys[place] = create_key(self.pool, org, project, scopes)[0]
        return self._keys[place]

    def client(self, org: str = "org-1", project: str = "project-1", **settings: Any) -> Client:
        client = Client(self.url, self.key(org, project), **settings)
        self.addCleanup(client.close)
        return client


class ServiceProcess:
    """`python -m plotarmor.service serve` as a process of its own. `kill` ends it as a crash does, and
    `start` brings it back on the same port."""

    def __init__(self, database_url: str) -> None:
        self._environment = {**os.environ, "PLOTARMOR_DATABASE_URL": database_url}
        self._process: subprocess.Popen[str] | None = None
        self.port = 0
        self.url = ""

    def start(self) -> str:
        command = [sys.executable, "-m", "plotarmor.service", "serve", "--port", str(self.port)]
        self._process = subprocess.Popen(command, cwd=ROOT, env=self._environment, stdout=subprocess.PIPE, text=True)
        assert self._process.stdout is not None
        line = self._process.stdout.readline()
        if not line.startswith("PlotArmor serves http://127.0.0.1:"):
            self.kill()
            raise RuntimeError(f"the service did not start: {line!r}")
        self.url = line.split()[-1]
        self.port = int(self.url.rsplit(":", 1)[1])
        return self.url

    def kill(self) -> None:
        if self._process is not None:
            if self._process.poll() is None:
                self._process.send_signal(signal.SIGKILL)
            self._process.wait(10)
            if self._process.stdout is not None:
                self._process.stdout.close()
            self._process = None
