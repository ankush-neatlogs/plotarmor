"""Behavior checks for the fake file storage tool pack."""

from __future__ import annotations

import os
import tempfile
import unittest

from plotarmor.interfaces import FoundEffect, ToolError
from plotarmor.sandbox.files import FilesPack


class FilesPackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pack = FilesPack()

    def test_write_read_list_delete(self) -> None:
        self.assertEqual(
            self.pack.write_file("docs/a.txt", "hello"),
            {"path": "docs/a.txt", "content": "hello"},
        )
        self.assertEqual(self.pack.read_file("docs/a.txt"), {"path": "docs/a.txt", "content": "hello"})
        self.assertEqual(self.pack.list_files()["files"], ["docs/a.txt"])
        self.assertEqual(self.pack.list_files("docs/")["files"], ["docs/a.txt"])
        self.assertEqual(self.pack.delete_file("docs/a.txt"), {"path": "docs/a.txt", "deleted": True})
        self.assertEqual(self.pack.list_files()["files"], [])
        self.assertEqual(len(self.pack.ledger), 2)

    def test_overwrite_and_repeat_write(self) -> None:
        self.pack.write_file("a.txt", "one")
        self.pack.write_file("a.txt", "two")
        self.assertEqual(self.pack.read_file("a.txt")["content"], "two")
        self.assertEqual(len(self.pack.ledger), 2)
        self.pack.write_file("a.txt", "two")
        self.assertEqual(len(self.pack.ledger), 2)

    def test_errors_have_no_effect(self) -> None:
        self.pack.write_file("a.txt", "one")
        cases = [
            (lambda: self.pack.read_file("missing.txt"), "file_not_found"),
            (lambda: self.pack.read_file(""), "invalid_path"),
            (lambda: self.pack.read_file("../secret"), "invalid_path"),
            (lambda: self.pack.write_file("../secret", "x"), "invalid_path"),
            (lambda: self.pack.write_file("b.txt", 123), "invalid_content"),
            (lambda: self.pack.delete_file("missing.txt"), "file_not_found"),
            (lambda: self.pack.delete_file("../secret"), "invalid_path"),
            (lambda: self.pack.list_files(None), "invalid_path"),
        ]
        for call, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(ToolError) as caught:
                    call()
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.pack.list_files()["files"], ["a.txt"])
        self.assertEqual(len(self.pack.ledger), 1)

    def test_no_path_reaches_real_disk(self) -> None:
        directory = tempfile.mkdtemp()
        real_path = os.path.join(directory, "never-created.txt")
        try:
            self.pack.write_file(real_path, "virtual")
            self.assertFalse(os.path.exists(real_path))
            self.assertEqual(self.pack.read_file(real_path)["content"], "virtual")
        finally:
            os.rmdir(directory)

    def test_read_back_and_slow_visibility(self) -> None:
        pack = FilesPack(visibility_delay_ms=25)
        written = pack.write_file("a.txt", "one")
        tool = pack.tools()["write_file"]
        assert tool.read_back is not None
        self.assertEqual(tool.read_back({"path": "a.txt"}), ())
        pack.advance(25)
        self.assertEqual(
            tool.read_back({"path": "a.txt"}),
            (FoundEffect("write-1", {"path": "a.txt", "content": "one"}, written),),
        )
        pack.delete_file("a.txt")
        pack.advance(25)
        deleted = pack.tools()["delete_file"].read_back
        assert deleted is not None
        self.assertEqual(deleted({"path": "a.txt"})[0].result, {"path": "a.txt", "deleted": True})

    def test_instances_and_snapshot(self) -> None:
        first = FilesPack()
        second = FilesPack()
        self.assertEqual(first.snapshot(), second.snapshot())
        first.write_file("a.txt", "one")
        self.assertEqual(second.list_files()["files"], [])
        self.assertNotEqual(first.snapshot(), second.snapshot())
        self.assertEqual(first.snapshot(), first.snapshot())

    def test_every_write_to_one_path_has_its_own_effect_id(self) -> None:
        """With the path as id, two writes looked like one, and a run with a write and a delete of one
        file could not be judged."""
        for content in ("one", "two"):
            self.pack.write_file("a.txt", content)
        self.pack.delete_file("a.txt")
        ids = [effect.id for effect in self.pack.effects()]
        self.assertEqual(len(set(ids)), 3, ids)


if __name__ == "__main__":
    unittest.main()
