"""What of a call is stored: without the fields that the owner names, and without secrets."""

from __future__ import annotations

import base64
import inspect
import json
import re
from collections.abc import Iterable, Iterator, Mapping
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

# --- Names of secrets ------------------------------------------------------------------------------

_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_SECRETS = frozenset(
    "password passwords passwd pwd passphrase secret secrets credential credentials bearer jwt".split()
)
_KEYS = frozenset("access api encryption private secret signing".split())  # an api key, and no other key
# Such tokens are counted: they are words of a model, and no secrets.
_COUNTS = tuple(
    "accepted audio average avg billable billed budget cache cached completion context count estimated extra generated"
    " image input left limit max maximum min minimum model num number output per prediction prompt reasoning rejected"
    " remaining response spent text thinking tool total unused used".split()
)
# Such a token is a place in a list. It is evidence, and it opens nothing.
_PLACES = tuple("continuation cursor next page pagination prev previous sync".split())
_HEADERS = frozenset(
    "access api auth bearer client header headers http id private proxy refresh request response secret session set x".split()
)
_FORMS = frozenset("b64 base64 confirm confirmation encoded hash header pem plain raw string text value".split())
# One word that holds several, such as `apikey` or `dbpassword`.
_JOINED = re.compile(
    r".*(password|passwd|pwd|passphrase|(api|access|secret|private)key)"
    r"|x?(api|access|private|secret|client|auth|session|refresh|id|bearer)?(secret|credentials?|authorization|(set)?cookie)"
)


def is_secret(name: str, value: Any = None) -> bool:
    """Whether `value`, or whatever is under this name, is a secret. The last words of a name say what the
    value is, so `db_password`, `openaiApiKey` and `Proxy-Authorization` are secrets. `password_policy_url` is
    a link, `token_count` a number and `next_page_token` a place in a list: they stay in the record."""
    words = [word.lower() for word in _WORD.findall(name)]
    while len(words) > 1 and (words[-1] in _FORMS or words[-1].isdigit()):
        words.pop()
    if not words or words[0] in ("is", "has"):
        return False
    last, before = words[-1], words[-2] if len(words) > 1 else ""
    if last in ("key", "keys"):
        return before in _KEYS
    for ending, harmless in (("tokens", _COUNTS), ("token", _PLACES)):
        if last.endswith(ending):
            joined = last.removesuffix(ending)  # as in `nextpagetoken`
            return not (joined.endswith(harmless) if joined else before in harmless) and not _is_count(value)
    if last in ("authorization", "cookie", "cookies"):  # `payment_authorization` is a business record
        return _HEADERS.issuperset(words[:-1])
    return last in _SECRETS or _JOINED.fullmatch(last) is not None


def _is_count(value: Any) -> bool:
    """A number, or some of them, as in `{"tokens": {"input": 900, "output": 60}}`. No token is a number."""
    items = value.values() if isinstance(value, dict) else value if isinstance(value, (list, tuple)) else (value,)
    return bool(items) and all(isinstance(item, (int, float)) for item in items)


def _is_hidden(key: Any, value: Any, redact: AbstractSet[str]) -> bool:
    return isinstance(key, str) and (key in redact or is_secret(key, value))


def _name_beside(record: Mapping[Any, Any]) -> Any:
    """What the `value` of a record is called, as in a list of headers: {"name": "Cookie", "value": ...}."""
    return next((record[key] for key in ("name", "key", "header") if isinstance(record.get(key), str)), None)


def _is_hidden_pair(item: Any, redact: AbstractSet[str]) -> bool:
    """A name with its secret, as headers are often listed: ("Authorization", ...)."""
    return isinstance(item, (list, tuple)) and len(item) == 2 and _is_hidden(item[0], item[1], redact)


# --- Secrets in free text --------------------------------------------------------------------------

_VALUE = r"[\w.~+/=-]"
# After a known scheme one value is taken, and otherwise the rest of the line or of the quoted text.
_HEADER = re.compile(
    rf"(\bauthorization[\"']?\s*[:=]\s*[\"']?)((?:bearer|basic|token)(?:\s|%20)+{_VALUE}+|[^\"'\r\n]+)", re.IGNORECASE
)
# "The bearer of this letter" is no secret: a token has a digit, or it is long.
_BEARER = re.compile(rf"(\bbearer(?:[\s:=]|%20)+)((?={_VALUE}*\d){_VALUE}{{4,}}|{_VALUE}{{20,}})", re.IGNORECASE)


_COOKIE = re.compile(r"(\bcookie[\"']?\s*:\s*[\"']?)([^\s=;\"']+=[^\"'\r\n]+)", re.IGNORECASE)
# A password in an address, or a token in place of the user. Each search starts at `://` and ends at a slash.
_ADDRESS = re.compile(r"(://[^\s/:@\"'<>]*:)[^\s/\"'<>]+(?=@)|(://)[^\s/:@\"'<>]{20,}(?=@)")
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----.*?"
    r"(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)",  # one that was cut has no end
    re.DOTALL,
)


def without_tokens(text: str) -> str:
    """The text without the secrets that can be told from the words around them: private keys, passwords in
    an address, Authorization and Cookie headers, and bearer tokens. The patterns take linear time."""
    text = _PRIVATE_KEY.sub(REDACTED, text)
    text = _ADDRESS.sub(lambda found: f"{found[1] or found[2]}{REDACTED}", text)
    for pattern in (_HEADER, _COOKIE, _BEARER):
        text = pattern.sub(rf"\1{REDACTED}", text)
    return text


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


def payload(value: Any, redact: tuple[str, ...] = (), *, clipped: bool = False) -> Payload:
    """Store `value` without the `redact` fields and secrets, at any depth, also inside JSON text.
    What has no JSON form is taken out by name, and the rest is still evidence.

    `clipped`: the source of an import had cut it, and nobody knows where. A list of what is removed would
    say that all the rest is whole, so what is taken out here leaves a mark in its place instead.

    The hash of a value that is too large covers what is left after that. A hash of the original
    would let someone who knows the rest try short secrets until the hash fits.
    """
    removed: list[str] = []
    try:
        cleaned = _clean(value, frozenset(redact), "", removed, 0, clipped)
    except ContractError:
        return Payload(PayloadState.NOT_JSON, None)
    if clipped and (stored := Payload.clipped(cleaned)).state is PayloadState.CLIPPED:
        return stored
    return _with_removed(Payload.of(cleaned), tuple(removed))


def _with_removed(stored: Payload, removed: tuple[str, ...]) -> Payload:
    if not removed or stored.state is PayloadState.NOT_JSON:
        return stored
    state = PayloadState.REDACTED if stored.state is PayloadState.COMPLETE else stored.state
    return Payload(state, stored.value, (*removed, *stored.removed), stored.sha256)


def _clean(
    value: Any, redact: frozenset[str], where: str, removed: list[str], depth: int, mark: bool = False
) -> Any:
    if depth > MAX_DEPTH:  # it may contain itself
        raise ContractError(where, "is nested too deep")
    if isinstance(value, (list, tuple)):
        kept: list[Any] = []
        for i, item in enumerate(value[:MAX_RECORDS]):
            if _is_hidden_pair(item, redact):
                removed.append(f"{where}{i}.1")
                kept.append([item[0], REDACTED])
            else:
                kept.append(_clean(item, redact, f"{where}{i}.", removed, depth + 1, mark))
        # Payload.of cuts a long list. What it leaves out needs no cleaning, but it has to see it.
        return [*kept, *value[MAX_RECORDS:]]
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        beside = _name_beside(value) if "value" in value else None
        for key, item in list(value.items()):
            if _is_hidden(key, item, redact) or (key == "value" and _is_hidden(beside, item, redact)):
                removed.append(where + key)
                if mark:
                    out[key] = REDACTED
                continue
            try:
                out[key] = _clean(item, redact, f"{where}{key}.", removed, depth + 1, mark)
            except ContractError:
                if depth:
                    raise
                out[key] = object()  # one endless argument, which Payload.of takes out by name
        return out
    if isinstance(value, str) and (record := _parsed(value)) is not None:
        before = len(removed)
        cleaned = _clean(record, redact, where, removed, depth + 1, mark)
        return json.dumps(cleaned, ensure_ascii=False) if len(removed) > before else value
    if isinstance(value, str) and (safe := without_tokens(value)) != value:
        removed.append(where.removesuffix(".") or "text")
        return safe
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


def error_info(
    error: BaseException, arguments: Mapping[str, Any], tool: ToolDef, *, known_values: Iterable[str] = ()
) -> ErrorInfo:
    name = type(error).__name__
    try:
        code, text = error_code(error), str(error)
    except Exception:  # noqa: BLE001 - `code` or the text can be made by code that fails
        code, text = name, ""
    known_code = code in (name, "timeout") or code in tool.errors  # none of these comes from the call
    return safe_error(
        code, text, arguments, tool.redact, known=known_values, known_code=known_code, instead=name
    )


def safe_error(
    code: str,
    text: str,
    arguments: Any,
    redact: tuple[str, ...] = (),
    *,
    known: Iterable[str] = (),
    known_code: bool = False,
    instead: str = "",
) -> ErrorInfo:
    """An error text often repeats what was sent, so the values of redacted fields are taken out of
    it, in each form that they can have. If a value has no known forms, the whole text goes, and `instead`
    takes the place of a code that may hold it."""
    length = len(text)
    try:
        forms: set[str] = set()
        for value in _hidden(arguments, frozenset(redact)):
            forms |= _forms(value)
            if sum(map(len, forms)) > _MAX_HIDDEN:
                raise _CannotList
        for value in known:
            forms |= _forms(value)
        code = code if known_code else without_tokens(_scrub(code, forms))
        text = without_tokens(_scrub(text[: 2 * MAX_ERROR_CHARS], forms))
    except Exception:  # noqa: BLE001 - _CannotList, or a value that fails when it is read
        code, text = code if known_code else instead, REDACTED
    if length > MAX_ERROR_CHARS:
        text = f"{text[:MAX_ERROR_CHARS]}... ({length} characters)"
    return ErrorInfo(_unicode(code), _unicode(text))


def _hidden(value: Any, redact: frozenset[str], hide: bool = False) -> Iterator[Any]:
    """The plain values below the redacted fields, and the names in them."""
    if isinstance(value, Mapping):
        beside = _name_beside(value) if "value" in value else None
        for key, item in value.items():
            if hide:
                yield key
            named = _is_hidden(key, item, redact) or (key == "value" and _is_hidden(beside, item, redact))
            yield from _hidden(item, redact, hide or named)
    elif isinstance(value, (list, tuple, AbstractSet)):
        for item in value:
            if _is_hidden_pair(item, redact):
                yield from _hidden(item[1], redact, True)
            else:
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
