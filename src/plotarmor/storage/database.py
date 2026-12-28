from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any


class Database:
    """Open short PostgreSQL transactions with a tenant-local RLS context."""

    def __init__(self, dsn: str, connect: Callable[[str], Any] | None = None) -> None:
        self.dsn = dsn
        self._connect = connect

    def connect(self) -> Any:
        if self._connect is not None:
            return self._connect(self.dsn)
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("PostgreSQL support needs the service extra") from exc
        return psycopg.connect(self.dsn)

    @contextmanager
    def transaction(
        self,
        org_id: str | None = None,
        project_id: str | None = None,
        *,
        api_key_hash: str | None = None,
    ) -> Iterator[Any]:
        connection = self.connect()
        try:
            with connection:
                with connection.cursor() as cursor:
                    if org_id is not None and project_id is not None:
                        cursor.execute(
                            "SELECT set_config('plotarmor.org_id', %s, true), "
                            "set_config('plotarmor.project_id', %s, true)",
                            (org_id, project_id),
                        )
                    if api_key_hash is not None:
                        cursor.execute(
                            "SELECT set_config('plotarmor.api_key_hash', %s, true)",
                            (api_key_hash,),
                        )
                    yield cursor
        finally:
            connection.close()

    @contextmanager
    def raw_transaction(self) -> Iterator[Any]:
        connection = self.connect()
        try:
            with connection:
                with connection.cursor() as cursor:
                    yield cursor
        finally:
            connection.close()

    @staticmethod
    def db_now_ms(cursor: Any) -> int:
        cursor.execute("SELECT floor(extract(epoch from clock_timestamp()) * 1000)::bigint")
        return int(cursor.fetchone()[0])

    @staticmethod
    def tenant_lock(cursor: Any, org_id: str, project_id: str, key: str) -> None:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0), hashtextextended(%s, 0))",
            (f"{org_id}\0{project_id}", key),
        )
