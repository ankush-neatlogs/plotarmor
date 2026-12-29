"""The stores of the service, in Postgres. They need the extra `service`: psycopg 3."""

from plotarmor.storage.actions import PostgresActionStore
from plotarmor.storage.audit import add_audit, list_audit, record_hash
from plotarmor.storage.certificate_keys import read_keys, store_keys
from plotarmor.storage.database import Database, StorageError
from plotarmor.storage.events import PostgresEventStore
from plotarmor.storage.keys import SCOPES, Principal, count_keys, create_key, find_key, revoke_key
from plotarmor.storage.migrations import check_migrated, migrate
from plotarmor.storage.records import PostgresRecordStore

__all__ = [
    "SCOPES",
    "add_audit",
    "list_audit",
    "read_keys",
    "record_hash",
    "Database",
    "PostgresActionStore",
    "PostgresEventStore",
    "PostgresRecordStore",
    "Principal",
    "StorageError",
    "check_migrated",
    "count_keys",
    "create_key",
    "find_key",
    "migrate",
    "revoke_key",
    "store_keys",
]
