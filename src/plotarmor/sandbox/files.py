"""Fake file storage: an in-memory map from virtual path to text. It never touches the real disk.

State shape:

    {"files": {"docs/a.txt": "hello"}}

Paths are plain keys in this dictionary. Parent traversal segments are rejected. `visibility_delay_ms`
hides new ledger effects from read-back until `advance()` moves the controlled clock.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.sandbox._base import Pack, object_schema, tool_call
from plotarmor.sandbox._normalize import text
from plotarmor.schema import ErrorMeaning, Idempotency, ReadBack, SideEffectKind, ToolDef


class FilesPack(Pack):
    name = "files"

    def __init__(
        self,
        state: Mapping[str, Any] | None = None,
        *,
        visibility_delay_ms: int = 0,
    ) -> None:
        self._files: dict[str, str] = {}
        super().__init__(state, visibility_delay_ms=visibility_delay_ms)

    def _load(self, state: Mapping[str, Any] | None) -> None:
        if state is None:
            state = {"files": {}}
        files = state.get("files", {})
        if not isinstance(files, (dict, list)):
            raise ValueError("files state needs a list or object of files")
        self._files = {}
        if isinstance(files, dict):
            for path, content in files.items():
                if not isinstance(path, str) or not isinstance(content, str):
                    raise ValueError("files state maps text paths to text content")
                self._files[path] = content
        else:
            for record in files:
                if not isinstance(record, dict):
                    raise ValueError("each file must be an object")
                path = record.get("path", record.get("id"))
                content = record.get("content")
                if not isinstance(path, str) or not isinstance(content, str):
                    raise ValueError("each file needs a text path and content")
                self._files[path] = content

    def _state(self) -> dict[str, Any]:
        return {"files": self._files}

    def state(self) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            return {
                "files": [
                    {"id": path, "path": path, "content": self._files[path]}
                    for path in sorted(self._files)
                ]
            }

    def _path(self, path: str) -> str:
        if not isinstance(path, str) or not path.strip() or "\x00" in path:
            raise ToolError("invalid_path", "The path must be non-empty text.")
        if ".." in path.split("/"):
            raise ToolError("invalid_path", "The path cannot contain a parent segment.")
        return path

    @tool_call
    def read_file(self, path: str) -> dict[str, Any]:
        """Read one file."""
        with self._lock:
            path = self._path(path)
            if path not in self._files:
                raise ToolError("file_not_found", f"File {path} was not found.")
            return {"path": path, "content": self._files[path]}

    @tool_call
    def write_file(self, path: str, content: str) -> dict[str, Any]:
        """Write or overwrite one file."""
        with self._lock:
            path = self._path(path)
            if not isinstance(content, str):
                raise ToolError("invalid_content", "The file content must be text.")
            if self._files.get(path) != content:
                self._files[path] = content
                result = {"path": path, "content": content}
                # A path can be written, deleted and written again, so it cannot name an effect.
                self._record(f"write-{len(self._ledger) + 1}", "write_file", result, result)
            return {"path": path, "content": content}

    @tool_call
    def list_files(self, prefix: str = "") -> dict[str, Any]:
        """List file paths, optionally with a prefix."""
        with self._lock:
            if not isinstance(prefix, str):
                raise ToolError("invalid_path", "The prefix must be text.")
            prefix = text(prefix, name="prefix")
            return {"files": sorted(path for path in self._files if path.startswith(prefix))}

    @tool_call
    def delete_file(self, path: str) -> dict[str, Any]:
        """Delete one file."""
        with self._lock:
            path = self._path(path)
            if path not in self._files:
                raise ToolError("file_not_found", f"File {path} was not found.")
            del self._files[path]
            result = {"path": path, "deleted": True}
            self._record(f"delete-{len(self._ledger) + 1}", "delete_file", {"path": path}, result)
            return result

    def _read_back_write(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("write_file", identity)

    def _read_back_delete(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("delete_file", identity)

    def tools(self) -> dict[str, Tool]:
        no_pagination = {
            "auth": "The in-memory store has no credentials.",
            "pagination": "The tool does not page results.",
            "rate_limits": "The in-memory store has no rate limit.",
        }
        return {
            "read_file": Tool(
                definition=ToolDef(
                    name="read_file",
                    version="1",
                    input_schema=object_schema({"path": {"type": "string"}}, ("path",)),
                    output_schema=object_schema(
                        {"path": {"type": "string"}, "content": {"type": "string"}},
                        ("path", "content"),
                    ),
                    side_effect=SideEffectKind.READ,
                    timeout_ms=1000,
                    permissions=("files:read",),
                    errors={
                        "file_not_found": ErrorMeaning.NO_EFFECT,
                        "invalid_path": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.read_file,
            ),
            "write_file": Tool(
                definition=ToolDef(
                    name="write_file",
                    version="1",
                    input_schema=object_schema(
                        {"path": {"type": "string"}, "content": {"type": "string"}},
                        ("path", "content"),
                    ),
                    output_schema=object_schema(
                        {"path": {"type": "string"}, "content": {"type": "string"}},
                        ("path", "content"),
                    ),
                    side_effect=SideEffectKind.DESTRUCTIVE,
                    timeout_ms=1000,
                    permissions=("files:write",),
                    identity_fields=("path",),
                    content_fields=("content",),
                    idempotency=Idempotency.NATURAL,
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "invalid_path": ErrorMeaning.NO_EFFECT,
                        "invalid_content": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.write_file,
                read_back=self._read_back_write,
            ),
            "list_files": Tool(
                definition=ToolDef(
                    name="list_files",
                    version="1",
                    input_schema=object_schema({"prefix": {"type": "string"}}),
                    output_schema=object_schema(
                        {"files": {"type": "array", "items": {"type": "string"}}},
                        ("files",),
                    ),
                    side_effect=SideEffectKind.READ,
                    timeout_ms=1000,
                    permissions=("files:read",),
                    errors={"invalid_path": ErrorMeaning.NO_EFFECT},
                    not_applicable=no_pagination,
                ),
                function=self.list_files,
            ),
            "delete_file": Tool(
                definition=ToolDef(
                    name="delete_file",
                    version="1",
                    input_schema=object_schema({"path": {"type": "string"}}, ("path",)),
                    output_schema=object_schema(
                        {"path": {"type": "string"}, "deleted": {"type": "boolean"}},
                        ("path", "deleted"),
                    ),
                    side_effect=SideEffectKind.DESTRUCTIVE,
                    timeout_ms=1000,
                    permissions=("files:write",),
                    identity_fields=("path",),
                    idempotency=Idempotency.NATURAL,
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "file_not_found": ErrorMeaning.NO_EFFECT,
                        "invalid_path": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.delete_file,
                read_back=self._read_back_delete,
            ),
        }
