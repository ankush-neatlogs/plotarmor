"""What of a call is stored: without the fields that the owner names, and without secrets."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from typing import Any

from plotarmor.interfaces import error_code
from plotarmor.schema import ContractError, ErrorInfo, Payload, PayloadState
from plotarmor.schema.base import copy_json

MAX_ERROR_CHARS = 4_000
_SECRET = re.compile(
    r"(x?(api|access|private|secret|client|auth|session|refresh|id|bearer)?"
    r"(password|passwd|passphrase|secret|secretkey|token|apikey|accesskey|privatekey|authorization"
    r"|credentials?|cookie|setcookie))"
)


def is_secret(name: str) -> bool:
    """`Api-Key`, `api_key` and `apiKey` are one name. `next_page_token` is not a secret."""
    return _SECRET.fullmatch(re.sub(r"[-_ ]", "", name).lower()) is not None


def payload(value: Any, redact: tuple[str, ...] = ()) -> Payload:
    """Store `value` without the `redact` fields and secrets, at any depth.

    A tool may return its record as JSON text. The same fields are then taken out of the text.
    """
    if isinstance(value, str):
        record = _parsed(value)
        if record is not None:
            stored = payload(record, redact)
            if stored.state is PayloadState.REDACTED:
                return Payload(stored.state, json.dumps(stored.value, ensure_ascii=False), stored.removed)
    try:
        value = copy_json(value)  # so that nobody changes it meanwhile, and it cannot contain itself
    except ContractError:
        return Payload(PayloadState.NOT_JSON, None)
    names = {name for name in _keys(value) if is_secret(name)}
    return Payload.of(value, (*redact, *names))


def arguments_payload(arguments: Mapping[str, Any], redact: tuple[str, ...]) -> Payload:
    """An argument without a JSON form, such as a connection that a framework passes in, is taken
    out by name. The others are still evidence."""
    data, objects = {}, []
    for name, value in arguments.items():
        try:
            data[name] = copy_json(value)
        except ContractError:
            objects.append(name)
    stored = payload(data, redact)
    if not objects:
        return stored
    if stored.state is PayloadState.COMPLETE:
        return Payload(PayloadState.REDACTED, stored.value, tuple(objects))
    return Payload(stored.state, stored.value, (*stored.removed, *objects), stored.sha256)


def error_info(error: BaseException, arguments: Mapping[str, Any], redact: tuple[str, ...]) -> ErrorInfo:
    """An error text often repeats what was sent, so the values of redacted fields go too."""
    try:
        code = error_code(error)
    except Exception:  # noqa: BLE001 - `code` can be a property that fails
        code = type(error).__name__
    try:
        text = str(error)
    except Exception:  # noqa: BLE001
        text = ""
    try:
        hidden = {str(value) for value in _values(arguments, redact)} - {"", "True", "False"}
    except Exception:  # noqa: BLE001 - nobody knows what the text must not say
        hidden, text = set(), "[redacted]"
    for value in sorted(hidden, key=len, reverse=True):
        code, text = code.replace(value, "[redacted]"), text.replace(value, "[redacted]")
    if len(text) > MAX_ERROR_CHARS:
        text = f"{text[:MAX_ERROR_CHARS]}... ({len(text)} characters)"
    return ErrorInfo(_unicode(code), _unicode(text))


def parse_record(value: Any) -> dict[str, Any] | None:
    """The record that a tool returned, as an object or as JSON text."""
    record = _parsed(value) if isinstance(value, str) else value
    return record if isinstance(record, dict) else None


def _parsed(text: str) -> Any:
    if text.lstrip()[:1] not in ("{", "["):
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _keys(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def _values(value: Any, redact: tuple[str, ...], hidden: bool = False) -> Iterator[Any]:
    """The plain values below the redacted fields."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            secret = key in redact or (isinstance(key, str) and is_secret(key))
            yield from _values(item, redact, hidden or secret)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _values(item, redact, hidden)
    elif hidden and isinstance(value, (str, int, float)):
        yield value


def _unicode(text: str) -> str:
    return text.encode(errors="replace").decode()
