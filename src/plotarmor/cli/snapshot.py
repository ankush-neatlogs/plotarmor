"""Reads somebody's SQLite file without a change to it, also while a program writes to it.

SQLite itself is not enough. A file in WAL mode, as PlotArmor makes them, gets two new files beside it when it
is opened to read, and in a folder that cannot be written it does not open. So a command works on a copy.
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path


@contextmanager
def snapshot(file: str) -> Iterator[Path]:
    """A private copy of the file as it is now, which is deleted afterwards. Raises OSError or sqlite3.Error."""
    source = Path(file).resolve()
    with tempfile.TemporaryDirectory(prefix="plotarmor-read-") as folder:  # only this user can open it
        copy = Path(folder) / "copy.db"
        for _ in range(10):
            for old in Path(folder).iterdir():
                old.unlink()
            copy.touch(mode=0o600)
            if _is_wal(source) and not _beside(source, "-shm").exists():
                # Every program that has it open keeps a -shm file, so nobody has.
                before = _state(source)
                _copy(source, copy)
                if _state(source) == before:
                    break
            else:
                uri = f"{source.as_uri()}?mode=ro"
                with closing(sqlite3.connect(uri, uri=True)) as db, closing(sqlite3.connect(copy)) as new:
                    db.backup(new)
                break
        else:
            raise sqlite3.OperationalError("it changes all the time. Try again")
        yield copy


def _is_wal(path: Path) -> bool:
    with path.open("rb") as file:
        return file.read(20)[18:] == b"\x02\x02"


def _beside(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _state(path: Path) -> list[tuple[int, int] | None]:
    found: list[tuple[int, int] | None] = []
    for one in (path, _beside(path, "-wal"), _beside(path, "-shm")):
        try:
            stat = one.stat()
            found.append((stat.st_mtime_ns, stat.st_size))
        except FileNotFoundError:
            found.append(None)
    return found


def _copy(source: Path, copy: Path) -> None:
    shutil.copyfile(source, copy)
    try:
        shutil.copyfile(_beside(source, "-wal"), _beside(copy, "-wal"))  # writes that are not in the file itself yet
    except FileNotFoundError:
        pass
