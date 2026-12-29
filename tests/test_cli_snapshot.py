"""No command changes the user's own files when it only reads them."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path

from plotarmor import cli
from plotarmor.runtime import SqliteEventStore
from plotarmor.shield import SqliteActionStore
from tests.test_cli_drift import live
from tests.test_cli_records import signed_directory

ROOT = Path(__file__).parent.parent
SCRATCH = "-shm"  # SQLite keeps the marks of its readers there, and nothing of the user


def files(folder: Path) -> dict[str, str]:
    found = {path: path for path in folder.rglob("*") if path.is_file()}
    return {
        str(path.relative_to(folder)): "" if path.name.endswith(SCRATCH) else hashlib.sha256(path.read_bytes()).hexdigest()
        for path in found
    }


class ReadOnlyTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.certified, self.home = self.folder / "certified", self.folder / "production"
        self.certificate_id, _ = signed_directory(self.certified)
        self.home.mkdir()
        self.events, self.claims = self.home / "events.db", self.home / "claims.db"

    def command(self, *arguments: str) -> tuple[int, str, str]:
        out, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
            code = cli.main(list(arguments))
        return code, out.getvalue(), errors.getvalue()

    def drift(self, runs: int) -> None:
        code, out, err = self.command("drift", str(self.certified), str(self.events))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"\n{runs} production run", out)

    @contextlib.contextmanager
    def nothing_changes(self, *, folder_can_be_written: bool = True) -> Iterator[None]:
        before = self.kept()
        if not folder_can_be_written:
            self.home.chmod(0o500)
        try:
            yield
        finally:
            self.home.chmod(0o700)
        self.assertEqual(self.kept(), before)

    def kept(self) -> dict[str, str]:
        """Every file but the reports that drift stores beside the certificate."""
        return {name: digest for name, digest in files(self.folder).items() if "/DriftReport/" not in name}

    def record(self, *names: str, mode: str = "WAL") -> None:
        store = SqliteEventStore(self.events)
        for name in names:
            for event in live(name):
                store.append(event)
        store.close()
        with contextlib.closing(sqlite3.connect(self.events)) as db:
            self.assertEqual(db.execute(f"PRAGMA journal_mode = {mode}").fetchone()[0].upper(), mode)

    def test_drift_leaves_the_event_file_and_its_folder_as_they_were(self) -> None:
        for mode in ("WAL", "DELETE"):
            self.events.unlink(missing_ok=True)
            self.record("live-1", mode=mode)
            for writable in (True, False):
                with self.subTest(mode, writable=writable), self.nothing_changes(folder_can_be_written=writable):
                    self.drift(1)

    def test_drift_answers_also_where_the_certificate_cannot_be_written(self) -> None:
        self.record("live-1")
        records = self.certified / "records"
        before = files(self.folder)
        records.chmod(0o500)
        try:
            code, out, err = self.command("drift", str(self.certified), str(self.events))
        finally:
            records.chmod(0o700)
        self.assertEqual(code, 0, out + err)
        self.assertIn("\n1 production run", out)
        self.assertIn(f"the report was not stored in {self.certified}: Permission denied", err)
        self.assertEqual(files(self.folder), before)

    def test_drift_while_another_process_writes_sees_what_is_only_in_the_wal(self) -> None:
        self.record("live-1")
        code = (
            "import sys; from plotarmor.runtime import SqliteEventStore; from tests.test_cli_drift import live\n"
            "store = SqliteEventStore(sys.argv[1])\n"
            "for name in ('live-2', 'live-3'):\n"
            "    for event in live(name): store.append(event)\n"
            "    print('written', flush=True); sys.stdin.readline()\n"
        )
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT)])}
        with subprocess.Popen(
            [sys.executable, "-c", code, str(self.events)], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as writer:
            assert writer.stdout is not None and writer.stdin is not None
            for runs, writable in ((2, True), (3, False)):
                self.assertEqual(writer.stdout.readline(), "written\n")
                self.assertTrue(self.events.with_name("events.db-wal").stat().st_size)
                with self.nothing_changes(folder_can_be_written=writable):
                    self.drift(runs)
                writer.stdin.write("on\n")
                writer.stdin.flush()
        self.assertEqual(writer.returncode, 0)
        self.drift(3)

    def test_drift_on_what_a_crash_or_a_copy_left(self) -> None:
        """The newest events are in the -wal file, and nobody has the file open."""
        store = SqliteEventStore(self.home / "open.db")
        self.addCleanup(store.close)
        for name in ("live-1", "live-2"):
            for event in live(name):
                store.append(event)
        for suffixes in (("", "-wal"), ("", "-wal", "-shm")):
            for suffix in ("", "-wal", "-shm"):
                self.events.with_name(f"events.db{suffix}").unlink(missing_ok=True)
            for suffix in suffixes:
                shutil.copyfile(self.home / f"open.db{suffix}", self.home / f"events.db{suffix}")
            for writable in (True, False):
                with self.subTest(suffixes, writable=writable), self.nothing_changes(folder_can_be_written=writable):
                    self.drift(2)

    def test_the_list_of_writes_in_doubt(self) -> None:
        for mode in ("WAL", "DELETE"):
            self.claims.unlink(missing_ok=True)
            SqliteActionStore(self.claims).close()
            with contextlib.closing(sqlite3.connect(self.claims)) as db:
                db.execute(f"PRAGMA journal_mode = {mode}")
            for writable in (True, False):
                with self.subTest(mode, writable=writable), self.nothing_changes(folder_can_be_written=writable):
                    self.assertEqual(self.command("settle", str(self.claims)), (0, "No write is in doubt.\n", ""))
        self.claims.write_text("something else", encoding="utf-8")
        with self.nothing_changes():
            code, out, err = self.command("settle", str(self.claims))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("cannot be read as a file with claims", err)

    def test_verify_and_check(self) -> None:
        with self.nothing_changes():
            self.assertEqual(self.command("verify", str(self.certified), self.certificate_id)[0], 0)
            self.assertEqual(self.command("check", str(ROOT / "examples" / "refund-recovered.json"))[0], 0)


if __name__ == "__main__":
    unittest.main()
