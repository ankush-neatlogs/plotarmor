"""A Postgres 16 server for the tests, and a fresh database for each test class.

- With `PLOTARMOR_TEST_POSTGRES` set to the URL of a superuser, that server is used. CI does this, and
  there the tests fail without it: a test that did not run has proven nothing.
- Otherwise, on a laptop, one container is started with Docker for the whole test process, on a random
  port, and removed when the process ends. It also stops by itself after an hour, in case the process
  is killed.
- Without Docker too, the tests are skipped on a laptop, with a message that says what to do.

All data is synthetic, and so are the passwords: they are made up for each run.
"""

from __future__ import annotations

import atexit
import os
import secrets
import shutil
import subprocess
import threading
import time
import unittest
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

IMAGE = "postgres:16-alpine"
NEEDS = (
    "These tests need Postgres 16. Start Docker, or set PLOTARMOR_TEST_POSTGRES to the URL of a superuser "
    "on a server that holds nothing else, such as postgresql://postgres:...@127.0.0.1:5432/postgres"
)
_lock = threading.Lock()
_server: str | None = None
# The role of the service belongs to the whole server, so all databases of a test process share it.
_SERVICE_PASSWORD = secrets.token_hex(16)


def server() -> str:
    """The URL of a superuser. Raises SkipTest on a laptop without Postgres and without Docker."""
    global _server
    with _lock:
        if _server is None:
            _server = os.environ.get("PLOTARMOR_TEST_POSTGRES") or _start_container()
        return _server


def _start_container() -> str:
    if os.environ.get("CI"):
        # CI gives the tests a Postgres of its own. Without it they fail: nothing is started here instead.
        raise RuntimeError(f"PLOTARMOR_TEST_POSTGRES is not set. {NEEDS}")
    docker = shutil.which("docker")
    running = docker and subprocess.run([docker, "info"], capture_output=True, check=False).returncode == 0
    if not running:
        raise unittest.SkipTest(NEEDS)
    assert docker is not None
    password = secrets.token_hex(16)
    started = subprocess.run(
        [docker, "run", "--detach", "--rm", "--label", f"plotarmor-test={os.getpid()}",
         "--env", f"POSTGRES_PASSWORD={password}", "--publish", "127.0.0.1::5432", IMAGE,
         # The server ends after an hour, and `--rm` then removes the container.
         "sh", "-c", "exec timeout 3600 docker-entrypoint.sh postgres"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    container = started.stdout.strip()
    atexit.register(subprocess.run, [docker, "rm", "--force", "--volumes", container], capture_output=True)
    port = subprocess.run(
        [docker, "port", container, "5432/tcp"], capture_output=True, text=True, check=True
    ).stdout.strip().rsplit(":", 1)[1]  # fmt: skip
    url = f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres"
    _wait_until_up(url)
    return url


def _wait_until_up(url: str) -> None:
    import psycopg

    deadline = time.monotonic() + 60
    while True:
        try:
            # The image starts a server once to set it up and then again, so ask twice.
            for _ in range(2):
                psycopg.connect(url, connect_timeout=2).close()
                time.sleep(0.2)
            return
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)


def with_database(url: str, name: str, user: str | None = None, password: str | None = None) -> str:
    parts = urlsplit(url)
    host = parts.netloc.rsplit("@", 1)[-1]
    who = parts.netloc.rsplit("@", 1)[0] if user is None else f"{quote(user)}:{quote(password or '')}"
    return urlunsplit((parts.scheme, f"{who}@{host}", f"/{name}", parts.query, ""))


class PostgresCase(unittest.TestCase):
    """A migrated database of its own for each test class. `admin_url` is the superuser who owns it, and
    `service_url` the role that the service uses, which is held to row-level security."""

    admin_url: str
    service_url: str
    MIGRATED = True  # False: the database is empty, for the tests of the migrations themselves

    @classmethod
    def setUpClass(cls) -> None:
        import psycopg

        super().setUpClass()
        root = server()
        name = f"test_{secrets.token_hex(6)}"
        with psycopg.connect(root, autocommit=True) as connection:
            connection.execute(f'CREATE DATABASE "{name}"')
        cls.addClassCleanup(_drop, root, name)
        cls.admin_url = with_database(root, name)
        cls.service_url = with_database(root, name, "plotarmor_service", _SERVICE_PASSWORD)
        if cls.MIGRATED:
            cls.migrate()

    @classmethod
    def migrate(cls, **settings: Any) -> list[str]:
        """Migrate as the owner, and let the service log in."""
        from plotarmor.storage import Database, migrate
        from plotarmor.storage.database import set_service_password

        admin = Database(cls.admin_url, connections=1, statement_seconds=60)
        try:
            ran = migrate(admin, **settings)
            with admin.anyone() as cursor:
                set_service_password(cursor, _SERVICE_PASSWORD)
            return ran
        finally:
            admin.close()

    def database(self, **settings: Any) -> Any:
        """A pool as the service has it. It is closed after the test."""
        from plotarmor.storage import Database

        database = Database(self.service_url, **settings)
        self.addCleanup(database.close)
        return database


def _drop(root: str, name: str) -> None:
    import psycopg

    with psycopg.connect(root, autocommit=True) as connection:
        connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
