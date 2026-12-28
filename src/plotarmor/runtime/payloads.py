"""What of a call is stored: without the fields that the owner names, and without secrets."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterator, Mapping
from collections.abc import Set as AbstractSet
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from typing import Any
from urllib.parse import quote, quote_plus
from uuid import UUID

from plotarmor.interfaces import error_code
from plotarmor.schema import ContractError, ErrorInfo, Payload, PayloadState, ToolDef
from plotarmor.schema.base import copy_json

MAX_ERROR_CHARS = 4_000
REDACTED = "[redacted]"
_PIECE = 4  # so many characters in a row of a hidden value are taken out, such as the end of a card
_MAX_HIDDEN = 100_000  # characters in all forms of the hidden values. Above that, the whole text goes
_SECRET = re.compile(
    r"(x?(api|access|private|secret|client|auth|session|refresh|id|bearer)?"
    r"(password|passwd|passphrase|secret|secretkey|token|apikey|accesskey|privatekey|authorization"
    r"|credentials?|cookie|setcookie))"
)


def is_secret(name: str) -> bool:
    """`Api-Key`, `api_key` and `apiKey` are one name. `next_page_token` is not a secret."""
    return _SECRET.fullmatch(re.sub(r"[-_ ]", "", name).lower()) is not None


# --- Values with a JSON form ---------------------------------------------------------------------


def payload(value: Any, redact: tuple[str, ...] = ()) -> Payload:
    """Store `value` without the `redact` fields and secrets, at any depth, also inside JSON text.

    The hash of a value that is too large covers what is left after that. A hash of the original
    would let someone who knows the rest try short secrets until the hash fits.
    """
    try:
        data = copy_json(value)  # so that nobody changes it meanwhile, and it cannot contain itself
    except ContractError:
        return Payload(PayloadState.NOT_JSON, None)
    removed: list[str] = []
    stored = Payload.of(_clean(data, frozenset(redact), "", removed))
    return _with_removed(stored, removed)


def arguments_payload(arguments: Mapping[str, Any], redact: tuple[str, ...]) -> Payload:
    """An argument without a JSON form, such as a connection that a framework passes in, is taken
    out by name. The others are still evidence."""
    data, objects = {}, []
    for name, value in arguments.items():
        try:
            data[name] = copy_json(value)
        except ContractError:
            objects.append(name)
    return _with_removed(payload(data, redact), objects)


def _with_removed(stored: Payload, removed: list[str]) -> Payload:
    if not removed:
        return stored
    state = PayloadState.REDACTED if stored.state is PayloadState.COMPLETE else stored.state
    return Payload(state, stored.value, (*stored.removed, *removed), stored.sha256)


def _clean(value: Any, redact: frozenset[str], where: str, removed: list[str]) -> Any:
    if isinstance(value, list):
        return [_clean(item, redact, f"{where}{i}.", removed) for i, item in enumerate(value)]
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in redact or is_secret(key):
                removed.append(where + key)
            else:
                out[key] = _clean(item, redact, f"{where}{key}.", removed)
        return out
    if isinstance(value, str) and (record := _parsed(value)) is not None:
        before = len(removed)
        cleaned = _clean(record, redact, where, removed)
        if len(removed) > before:
            return json.dumps(cleaned, ensure_ascii=False)
    return value


def parse_record(value: Any) -> dict[str, Any] | None:
    """The record that a tool returned, as an object or as JSON text."""
    record = _parsed(value) if isinstance(value, str) else value
    try:
        return copy_json(record) if isinstance(record, dict) else None
    except ContractError:
        return None


def _parsed(text: str) -> Any:
    """An object, a list, or a text that may hold one of them in turn."""
    if text.lstrip()[:1] not in ("{", "[", '"'):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


# --- The text of an error --------------------------------------------------------------------------


class _CannotList(Exception):
    """A hidden value can show up in a text in ways that nobody can list."""


def error_info(error: BaseException, arguments: Mapping[str, Any], tool: ToolDef) -> ErrorInfo:
    """An error text often repeats what was sent, so the values of redacted fields are taken out of
    it, in each form that they can have. If a value has no known forms, the whole text goes."""
    name = type(error).__name__
    try:
        code, text = error_code(error), str(error)
    except Exception:  # noqa: BLE001 - `code` or the text can be made by code that fails
        code, text = name, ""
    length = len(text)
    safe = code in (name, "timeout") or code in tool.errors  # none of these comes from the call
    try:
        forms: set[str] = set()
        for value in _hidden(arguments, frozenset(tool.redact)):
            forms |= _forms(value)
            if sum(map(len, forms)) > _MAX_HIDDEN:
                raise _CannotList
        code, text = code if safe else _scrub(code, forms), _scrub(text[: 2 * MAX_ERROR_CHARS], forms)
    except Exception:  # noqa: BLE001 - _CannotList, or a value that fails when it is read
        code, text = code if safe else name, REDACTED
    if length > MAX_ERROR_CHARS:
        text = f"{text[:MAX_ERROR_CHARS]}... ({length} characters)"
    return ErrorInfo(_unicode(code), _unicode(text))


def _hidden(value: Any, redact: frozenset[str], hide: bool = False) -> Iterator[Any]:
    """The plain values below the redacted fields, and the names in them."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if hide:
                yield key
            named = isinstance(key, str) and (key in redact or is_secret(key))
            yield from _hidden(item, redact, hide or named)
    elif isinstance(value, (list, tuple, AbstractSet)):
        for item in value:
            yield from _hidden(item, redact, hide)
    elif hide:
        yield value
    elif isinstance(value, str):
        if (record := _parsed(value)) is not None:
            yield from _hidden(record, redact)
    elif any(name in redact or is_secret(name) for name in _attributes(value)):
        raise _CannotList


def _attributes(value: Any) -> Iterator[str]:
    yield from getattr(value, "__dict__", ())
    for kind in type(value).__mro__:
        slots = kind.__dict__.get("__slots__", ())
        yield from (slots,) if isinstance(slots, str) else slots


def _forms(value: Any) -> set[str]:
    """How the value can look in a text."""
    if value is None or isinstance(value, bool):
        return set()  # it says nothing
    if isinstance(value, (str, bytes, bytearray)) and len(value) > _MAX_HIDDEN:
        raise _CannotList
    forms = {str(value), repr(value)}
    if isinstance(value, Enum):
        forms |= {value.name} | _forms(value.value)
    elif isinstance(value, str):
        forms |= _text_forms(value)
    elif isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        forms |= {repr(raw), raw.hex(), raw.hex().upper(), raw.hex(" "), raw.hex(":")}
        forms |= {base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()}
        for encoding in ("utf-8", "latin-1", "utf-16"):
            forms |= _text_forms(raw.decode(encoding, errors="replace"))
    elif isinstance(value, UUID):
        forms |= {value.hex}
    elif isinstance(value, (int, float, Decimal)):
        forms |= {f"{value:,}"} | ({f"{value:g}", f"{value:.2f}"} if value == value else set())
    elif isinstance(value, (date, time)):
        forms |= {value.isoformat()}
    elif not isinstance(value, (complex, timedelta, PurePath)):
        raise _CannotList
    return forms


def _text_forms(text: str) -> set[str]:
    raw = text.encode(errors="surrogatepass")
    quoted = {repr(text), repr(raw)[1:], json.dumps(text), json.dumps(text, ensure_ascii=False)}
    forms = {text, text.strip(), text.lower(), text.upper(), quote(raw), quote_plus(raw), raw.hex()}
    forms |= {form[1:-1] for form in quoted}
    # In a container that also holds the other kind of quote, Python escapes this one.
    forms |= {form.replace("'", "\\'") for form in list(forms)}
    return forms | {base64.b64encode(raw).decode()}


def _scrub(text: str, forms: set[str]) -> str:
    """Take out every form, and every piece of one: libraries shorten long values in the middle."""
    pieces = {form[i : i + _PIECE] for form in forms for i in range(len(form) - _PIECE + 1)}
    hidden = bytearray(len(text))
    for i in range(len(text) - _PIECE + 1):
        if text[i : i + _PIECE] in pieces:
            hidden[i : i + _PIECE] = b"\1" * _PIECE
    for form in forms:
        start = text.find(form) if 0 < len(form) < _PIECE else -1
        while start >= 0:
            hidden[start : start + len(form)] = b"\1" * len(form)
            start = text.find(form, start + 1)
    out: list[str] = []
    for i, character in enumerate(text):
        if not hidden[i]:
            out.append(character)
        elif i == 0 or not hidden[i - 1]:
            out.append(REDACTED)
    return "".join(out)


def _unicode(text: str) -> str:
    return text.encode(errors="replace").decode()
