"""The two Google models released for the BENCH-101 experiment."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from measurements.openrouter import NotAllowed
from measurements.responses_bridge import Ledger

URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
ALLOWED = frozenset({"gemini-3.5-flash-lite", "gemini-3.1-flash-lite"})
OUTPUT_LIMIT = 4096
LIMIT_USD = 24.00


def check(url: str, body: Any, *, output_limit: int | None = None) -> None:
    """Require the exact endpoint, model, and single output reservation."""
    address = urlsplit(url)
    if url != URL or address.scheme != "https":
        raise NotAllowed("the Google gate requires its exact HTTPS completion endpoint")
    if not isinstance(body, dict) or not isinstance(body.get("model"), str) or body["model"] not in ALLOWED:
        raise NotAllowed("the Google model is not released for this experiment")
    if "models" in body or "provider" in body:
        raise NotAllowed("fallback models and provider routes are not allowed")
    if "n" in body and (type(body["n"]) is not int or body["n"] != 1):
        raise NotAllowed("only one completion is allowed")
    fields = [name for name in ("max_tokens", "max_completion_tokens", "max_output_tokens") if name in body]
    if output_limit != OUTPUT_LIMIT or type(output_limit) is not int or len(fields) != 1:
        raise NotAllowed("Google requires one pinned 4096-token output limit")
    if type(body[fields[0]]) is not int or body[fields[0]] != OUTPUT_LIMIT:
        raise NotAllowed("Google requires one pinned 4096-token output limit")
    if "stream" in body and body["stream"] is not False:
        raise NotAllowed("the Google gate requires a non-streamed completion")


def reserve(ledger: Ledger, body: dict[str, Any]) -> tuple[bytes, float]:
    check(URL, body, output_limit=ledger.output_limit)
    ledger.check_model(body["model"])
    data = json.dumps(body, allow_nan=False).encode()
    return data, ledger.hold(len(data))
