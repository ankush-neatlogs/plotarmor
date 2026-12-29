"""Connections to Postgres, and the transactions that name their project.

Row-level security shows a transaction only the rows of the project that it has named. `Database.project`
names it, so a query that forgets its WHERE still cannot reach another project. The role of the service
must be held to that: `check_role` refuses a superuser and a role with BYPASSRLS.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from typing import Any

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool, PoolTimeout

from plotarmor.contract import ContractError

Cursor = psycopg.Cursor[tuple[Any, ...]]

# Raised for a value of the caller: by psycopg itself for a NUL character, and by the server for one in JSON.
_NOT_STORABLE = (
    psycopg.DataError, psycopg.errors.UntranslatableCharacter, psycopg.errors.NumericValueOutOfRange,
)  # fmt: skip


class StorageError(Exception):
    """The database could not do its work. The message says what happened and what to do."""


class Database:
    """A pool of connections to one database. It is safe to share between threads, and not between
    processes: a forked child opens its own.

    `wait_seconds` is how long a call waits for a free connection, and `statement_seconds` how long for
    one statement, including a lock that another call holds.
    """

    def __init__(
        self,
        url: str,
        *,
        connections: int = 8,
        wait_seconds: float = 2.0,
        statement_seconds: float = 5.0,
    ) -> None:
        limit = int(statement_seconds * 1000)
        options = (
            f"-c statement_timeout={limit} -c lock_timeout={limit} "
            f"-c idle_in_transaction_session_timeout={2 * limit} "
            # A claim that the service has confirmed must survive a crash of the database server.
            "-c synchronous_commit=on -c default_transaction_isolation=read\\ committed"
        )
        self._wait_seconds = wait_seconds
        # What to do around each transaction, the wait for a connection included: the service times it.
        self.around: Callable[[], AbstractContextManager[None]] = nullcontext
        self._pool = ConnectionPool(
            url,
            kwargs={"options": options, "connect_timeout": max(1, round(wait_seconds))},
            min_size=1,
            max_size=connections,
            timeout=wait_seconds,
            # A connection that the server has closed, as after its restart, is replaced before use.
            check=ConnectionPool.check_connection,
            open=False,
        )
        self._pool.open()

    def close(self) -> None:
        self._pool.close()

    def connections(self) -> dict[str, int]:
        """How many are idle and used, and how many calls wait for one."""
        now = self._pool.get_stats()
        idle = now.get("pool_available", 0)
        return {"idle": idle, "used": now.get("pool_size", 0) - idle, "waiting": now.get("requests_waiting", 0)}

    def wait(self, seconds: float = 30.0) -> None:
        """Wait until the database answers, as at the start of the service."""
        try:
            self._pool.wait(seconds)
        except PoolTimeout as exc:
            raise StorageError(f"the database did not answer within {seconds:g} seconds") from exc

    @contextmanager
    def project(self, org_id: str, project_id: str, *, snapshot: bool = False) -> Iterator[Cursor]:
        """One transaction for this project. A read-only snapshot keeps every page at the same commit."""
        with self._transaction() as cursor:
            if snapshot:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cursor.execute(
                "SELECT set_config('plotarmor.org_id', %s, true), set_config('plotarmor.project_id', %s, true)",
                (org_id, project_id),
            )
            yield cursor

    @contextmanager
    def key(self, key_sha256: str) -> Iterator[Cursor]:
        """One transaction that sees only the stored row of the key with this hash."""
        with self._transaction() as cursor:
            cursor.execute("SELECT set_config('plotarmor.key_sha256', %s, true)", (key_sha256,))
            yield cursor

    @contextmanager
    def anyone(self) -> Iterator[Cursor]:
        """One transaction that has named no project. It sees no row of any tenant, unless its role is
        above the policies, as the one that runs the migrations is."""
        with self._transaction() as cursor:
            yield cursor

    def check_role(self) -> None:
        """Raise unless this role is held to row-level security and can use the tables."""
        with self.anyone() as cursor:
            cursor.execute(
                "SELECT current_user, rolsuper OR rolbypassrls, pg_has_role('plotarmor_service', 'USAGE') "
                "FROM pg_roles WHERE rolname = current_user"
            )
            name, above, member = cursor.fetchone() or ("?", True, False)
        if above:
            raise StorageError(
                f"the database role {name} is not held to row-level security, so one tenant could read "
                "another. Connect the service as plotarmor_service"
            )
        if not member:
            raise StorageError(
                f"the database role {name} may not use the tables of PlotArmor. Connect as plotarmor_service"
            )

    @contextmanager
    def advisory_lock(self, key: int) -> Iterator[Any]:
        """Hold one advisory lock on one pool connection across several transactions."""
        try:
            with self._pool.connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_lock(%s)", (key,))
                connection.commit()
                try:
                    yield connection
                finally:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT pg_advisory_unlock(%s)", (key,))
                    connection.commit()
        except PoolTimeout as exc:
            raise StorageError(
                f"no connection to the database within {self._wait_seconds:g} seconds. Check that it runs"
            ) from exc
        except psycopg.errors.QueryCanceled as exc:
            raise StorageError("the database took too long to answer") from exc
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            raise StorageError(f"the database failed: {_first_line(exc)}") from exc

    @contextmanager
    def _transaction(self) -> Iterator[Cursor]:
        try:
            with self.around(), self._pool.connection() as connection, connection.cursor() as cursor:
                yield cursor
        except PoolTimeout as exc:
            raise StorageError(
                f"no connection to the database within {self._wait_seconds:g} seconds. Check that it runs"
            ) from exc
        except psycopg.DataError as exc:
            if type(exc) not in _NOT_STORABLE:
                raise
            raise ContractError("request", "holds a NUL character or a number that is too large") from exc
        except psycopg.errors.QueryCanceled as exc:
            raise StorageError("the database took too long to answer") from exc
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            raise StorageError(f"the database failed: {_first_line(exc)}") from exc


def set_service_password(cursor: Cursor, password: str) -> None:
    """Let the service log in as plotarmor_service. The password leaves this process only as a hash, so
    it is in no log of the server."""
    hashed = cursor.connection.pgconn.encrypt_password(password.encode(), b"plotarmor_service", b"scram-sha-256")
    cursor.execute(sql.SQL("ALTER ROLE plotarmor_service LOGIN PASSWORD {}").format(sql.Literal(hashed.decode())))


def _first_line(exc: BaseException) -> str:
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0]
