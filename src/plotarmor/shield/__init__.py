"""The Idempotency Shield: it keeps a repeated call from having a second effect in the real world."""

from plotarmor.shield.layer import Shield
from plotarmor.shield.sqlite import ActionStoreError, SqliteActionStore

__all__ = ["ActionStoreError", "Shield", "SqliteActionStore"]
