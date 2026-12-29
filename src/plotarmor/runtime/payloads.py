"""What of a call is stored: without the fields that the owner names, and without secrets."""

from __future__ import annotations

import base64
import inspect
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

from plotarmor.contract import MAX_DEPTH, MAX_RECORDS
from plotarmor.interfaces import error_code
from plotarmor.schema import ContractError, ErrorInfo, Payload, PayloadState, ToolDef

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


def must_be_there(value: Any, call: str) -> None:
    """Refuse the promise of an answer in the place of the answer: whoever forgot to await an agent has not run
    it, and nothing else would say so. `call` is how the owner wrote it."""
    if inspect.isawaitable(value):
        if inspect.iscoroutine(value):
            value.close()  # it will never run, and this error says more than Python's own warning
        raise TypeError(
            f"{call} got something that is still to be awaited, so the agent has not run or has not ended. Await "
            f"it first, in an async function: {call.replace('...', 'await ...')}"
        )


# --- Values with a JSON form ---------------------------------------------------------------------


def payload(value: Any, redact: tuple[str, ...] = ()) -> Payload:
    """Store `value` without the `redact` fields and secrets, at any depth, also inside JSON text.
    What has no JSON form is taken out by name, and the rest is still evidence.

    The hash of a value that is too large covers what is left after that. A hash of the original
    would let someone who knows the rest try short secrets until the hash fits.
    """
    removed: list[str] = []
    try:
        cleaned = _clean(value, frozenset(redact), "", removed, 0)
    except ContractError:
        return Payload(PayloadState.NOT_JSON, None)
    return _with_removed(Payload.of(cleaned), tuple(removed))


def _with_removed(stored: Payload, removed: tuple[str, ...]) -> Payload:
    if not removed or stored.state is PayloadState.NOT_JSON:
        return stored
    state = PayloadState.REDACTED if stored.state is PayloadState.COMPLETE else stored.state
    return Payload(state, stored.value, (*removed, *stored.removed), stored.sha256)


def _clean(value: Any, redact: frozenset[str], where: str, removed: list[str], depth: int) -> Any:
    if depth > MAX_DEPTH:  # it may contain itself
        raise ContractError(where, "is nested too deep")
    if isinstance(value, (list, tuple)):
        # Payload.of cuts a long list. What it leaves out needs no cleaning, but it has to see it.
        items = enumerate(value[:MAX_RECORDS])
        kept = [_clean(item, redact, f"{where}{i}.", removed, depth + 1) for i, item in items]
        return [*kept, *value[MAX_RECORDS:]]
    if isinstance(value, dict):
        out = {}
        for key, item in list(value.items()):
            if isinstance(key, str) and (key in redact or is_secret(key)):
                removed.append(where + key)
                continue
            try:
                out[key] = _clean(item, redact, f"{where}{key}.", removed, depth + 1)
            except ContractError:
                if depth:
                    raise
                out[key] = object()  # one endless argument, which Payload.of takes out by name
        return out
    if isinstance(value, str) and (record := _parsed(value)) is not None:
        before = len(removed)
        cleaned = _clean(record, redact, where, removed, depth + 1)
        if len(removed) > before:
            return json.dumps(cleaned, ensure_ascii=False)
    return value


def record_of(stored: Payload) -> Payload | None:
    """The object in a payload, which a tool may also have returned as JSON text."""
    if isinstance(stored.value, dict):
        return stored
    record = _parsed(stored.value) if isinstance(stored.value, str) else None
    if not isinstance(record, dict) or stored.state is PayloadState.CLIPPED:
        return None
    return _with_removed(Payload.of(record), stored.removed)


def field_of(value: Any, name: str) -> Any:
    """A field of the record that a tool returned, as an object or as JSON text."""
    record = _parsed(value) if isinstance(value, str) else value
    return record.get(name) if isinstance(record, dict) else None


def _parsed(text: str) -> Any:
    """An object, a list, or a text that may hold one of them in turn."""
    if text.lstrip()[:1] not in ("{", "[", '"'):
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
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
