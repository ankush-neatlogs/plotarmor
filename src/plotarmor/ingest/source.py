"""Source text, positions, raw references and a small JSON span scanner."""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from plotarmor.contract import MAX_DEPTH

from .types import Place, Ref


@dataclass(frozen=True, slots=True)
class SourceLine:
    number: int
    text: str
    sha256: str

    def ref(self, source_name: str, column: int | None = None) -> Ref:
        return Ref(
            source_name,
            Place(self.number, column if column is not None else 1, f"line[{self.number}]"),
            self.sha256,
        )


@dataclass(frozen=True, slots=True)
class SourceText:
    text: str
    whole_hash: str
    lines: tuple[SourceLine, ...]
    source_name: str
    ref: Ref


class SourceEncodingError(Exception):
    def __init__(self, message: str, sha256: str, line: int, column: int) -> None:
        super().__init__(message)
        self.sha256 = sha256
        self.line = line
        self.column = column


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_lines(source: bytes | str | Iterable[str | bytes]) -> tuple[str, str]:
    if isinstance(source, (bytes, bytearray, memoryview)):
        raw = bytes(source)
        whole = hashlib.sha256(raw).hexdigest()
        try:
            return raw.decode("utf-8"), whole
        except UnicodeDecodeError as exc:
            before = raw[: exc.start]
            line = before.count(b"\n") + 1
            last = before.rfind(b"\n")
            column = exc.start - last
            raise SourceEncodingError(
                f"source is not UTF-8 text: {exc.reason} at byte {exc.start}", whole, line, column
            ) from None
    if isinstance(source, str):
        return source, sha256_text(source)
    if not isinstance(source, Iterable):
        raise ValueError("source must be bytes or an iterable of lines")
    lines: list[str] = []
    for index, item in enumerate(source, start=1):
        if isinstance(item, (bytes, bytearray, memoryview)):
            raw_item = bytes(item)
            try:
                text = raw_item.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SourceEncodingError(
                    f"line {index} is not UTF-8 text: {exc.reason}",
                    hashlib.sha256(raw_item).hexdigest(),
                    index,
                    1,
                ) from None
        elif isinstance(item, str):
            text = item
        else:
            raise ValueError("each source line must be text or bytes")
        if text.endswith("\r\n"):
            text = text[:-2]
        elif text.endswith(("\n", "\r")):
            text = text[:-1]
        lines.append(text)
    text = "\n".join(lines)
    return text, sha256_text(text)


def read_source(source: bytes | str | Iterable[str | bytes], source_name: str) -> SourceText:
    text, whole_hash = _read_lines(source)
    physical = text.splitlines()
    lines = tuple(
        SourceLine(number, line, sha256_text(line)) for number, line in enumerate(physical, start=1)
    )
    ref = Ref(source_name, Place(1, 1, "$"), whole_hash)
    return SourceText(text, whole_hash, lines, source_name, ref)


def line_place(number: int, column: int | None, path: str) -> Place:
    return Place(number, column, path)


def place_for_offset(text: str, offset: int, path: str) -> Place:
    offset = max(0, min(offset, len(text)))
    line_starts = [0]
    find = text.find("\n")
    while find != -1:
        line_starts.append(find + 1)
        find = text.find("\n", find + 1)
    index = bisect_right(line_starts, offset) - 1
    return Place(index + 1, offset - line_starts[index] + 1, path)


def json_error_place(text: str, error: json.JSONDecodeError, path: str = "$") -> Place:
    return Place(max(1, error.lineno), max(1, error.colno), path)


class JsonDepthError(Exception):
    """The JSON nesting is deeper than the importer can walk safely."""

    def __init__(self, path: str) -> None:
        super().__init__(f"JSON value at {path} is nested more than {MAX_DEPTH} levels deep")


class _JsonScanner:
    """Record the exact slices of each JSON value. The input must already be valid JSON."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.index = 0
        self.spans: dict[str, tuple[int, int]] = {}

    def run(self) -> dict[str, tuple[int, int]]:
        self._value("$", 0)
        self._skip()
        if self.index != len(self.text):
            raise ValueError("trailing text")
        return self.spans

    def _skip(self) -> None:
        text = self.text
        while self.index < len(text) and text[self.index] in " \t\r\n":
            self.index += 1

    def _value(self, path: str, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise JsonDepthError(path)
        self._skip()
        start = self.index
        if self.index >= len(self.text):
            raise ValueError("unexpected end")
        char = self.text[self.index]
        if char == "{":
            self._object(path, depth)
        elif char == "[":
            self._array(path, depth)
        elif char == '"':
            self._string()
        else:
            self._atom()
        self.spans[path] = (start, self.index)

    def _object(self, path: str, depth: int) -> None:
        self.index += 1
        self._skip()
        if self.text[self.index] == "}":
            self.index += 1
            return
        while True:
            self._skip()
            key_start = self.index
            self._string()
            key = json.loads(self.text[key_start : self.index])
            self._skip()
            if self.text[self.index] != ":":
                raise ValueError("missing colon")
            self.index += 1
            field = f".{key}" if key.isidentifier() else f"[{json.dumps(key)}]"
            self._value(path + field, depth + 1)
            self._skip()
            char = self.text[self.index]
            if char == ",":
                self.index += 1
                continue
            if char == "}":
                self.index += 1
                return
            raise ValueError("bad object")

    def _array(self, path: str, depth: int) -> None:
        self.index += 1
        self._skip()
        if self.text[self.index] == "]":
            self.index += 1
            return
        index = 0
        while True:
            self._value(f"{path}[{index}]", depth + 1)
            index += 1
            self._skip()
            char = self.text[self.index]
            if char == ",":
                self.index += 1
                continue
            if char == "]":
                self.index += 1
                return
            raise ValueError("bad array")

    def _string(self) -> None:
        if self.text[self.index] != '"':
            raise ValueError("bad string")
        self.index += 1
        text = self.text
        while self.index < len(text):
            char = text[self.index]
            if char == "\\":
                self.index += 2
                continue
            self.index += 1
            if char == '"':
                return
        raise ValueError("unterminated string")

    def _atom(self) -> None:
        text = self.text
        start = self.index
        while self.index < len(text) and text[self.index] not in " \t\r\n,]}":
            self.index += 1
        if self.index == start:
            raise ValueError("empty value")


def json_spans(text: str) -> dict[str, tuple[int, int]]:
    """Map a JSON path such as `$.resourceSpans[0]` to (start, end) character offsets."""
    try:
        return _JsonScanner(text).run()
    except (ValueError, IndexError, json.JSONDecodeError):
        return {}


def raw_ref(text: str, spans: dict[str, tuple[int, int]], path: str, source: SourceText) -> Ref:
    span = spans.get(path)
    if span is None:
        return Ref(source.source_name, place_for_offset(text, 0, path), source.whole_hash)
    start, end = span
    return Ref(source.source_name, place_for_offset(text, start, path), sha256_text(text[start:end]))


def ref_from_value(source: SourceText, value: Any, path: str) -> Ref:
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return Ref(source.source_name, Place(1, 1, path), sha256_text(raw))


def line_ref(line: SourceLine, source_name: str, suffix: str | None = None) -> Ref:
    path = f"line[{line.number}]"
    if suffix:
        path = f"{path}.{suffix}"
    column = 1
    if line.text:
        stripped = len(line.text) - len(line.text.lstrip())
        column = stripped + 1
    return Ref(source_name, Place(line.number, column, path), line.sha256)
