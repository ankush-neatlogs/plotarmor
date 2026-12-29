"""A benchmark request must match both the allowed list and its own reserved budget."""

from __future__ import annotations

import http.client
import json
import urllib.error
from typing import Any
from urllib.parse import urlsplit

from measurements.answer_keys import contains_key_in_answer
from measurements.responses_bridge import CapReached, Ledger
from plotarmor.contract import ContractError, loads
from plotarmor.models.keys import without_key

ALLOWED = frozenset(
    {
        "deepseek/deepseek-v4.1-flash-1214",
        "deepseek/deepseek-v4.1-flash",
        "anthropic/claude-haiku-5.5",
        "qwen/qwen3.8-flash",
    }
)
CLAUDE_PREFIX = "anthropic/claude-"
RELEASED_CLAUDE = "anthropic/claude-haiku-5.5"  # by Ankush, for benchmarks, on 29 December 2026
_OUTPUT_FIELDS = ("max_tokens", "max_completion_tokens", "max_output_tokens")


class NotAllowed(BaseException):
    """Not an Exception: a benchmark would take that for a passing failure and try again."""


def check(url: str, body: Any, *, output_limit: int | None = None) -> None:
    """Raise unless one pinned, listed model uses one OpenRouter completion."""
    address = urlsplit(url)
    if (address.scheme, address.hostname) != ("https", "openrouter.ai"):
        raise NotAllowed(f"this gate only leads to OpenRouter, not to {address.hostname}")
    given = body if isinstance(body, dict) else {}
    model = given.get("model")
    if isinstance(model, str) and model.startswith(CLAUDE_PREFIX) and model != RELEASED_CLAUDE:
        raise NotAllowed("Claude calls require explicit release from Ankush through the main thread")
    if not isinstance(model, str) or model not in ALLOWED:
        raise NotAllowed(f"not allowed through OpenRouter without the user's yes: {[model]}")
    if "models" in given:
        raise NotAllowed("fallback models are not allowed")
    if "n" in given and (isinstance(given["n"], bool) or not isinstance(given["n"], int) or given["n"] != 1):
        raise NotAllowed("only one completion is allowed")
    fields = [name for name in _OUTPUT_FIELDS if name in given]
    if output_limit is not None:
        if isinstance(output_limit, bool) or not isinstance(output_limit, int) or output_limit <= 0:
            raise NotAllowed("the pinned output limit is invalid")
        if len(fields) != 1:
            raise NotAllowed("the request has no single pinned output limit")
        value = given[fields[0]]
        if isinstance(value, bool) or not isinstance(value, int) or value != output_limit:
            raise NotAllowed("the request output limit is not the single pinned cap")
    elif fields:
        raise NotAllowed("the request has no pinned output limit")


def reserve(ledger: Ledger, body: dict[str, Any]) -> tuple[bytes, float]:
    """Reserve for the exact bytes that the gate will send."""
    check("https://openrouter.ai/api/v1/chat/completions", body, output_limit=ledger.output_limit)
    ledger.check_model(body["model"])
    data = json.dumps(body, allow_nan=False).encode()
    return data, ledger.hold(len(data))


def read_answer(ledger: Ledger, held: float, raw: bytes, key: str) -> dict[str, Any]:
    """Ambiguous usage is not evidence that a provider charged less than the hold. An answer with `key`, which
    this process sent, is not read at all."""
    if without_key(key, raw)[1]:
        raise ledger.key_came_back(held, "an answer")
    try:
        answer = loads(raw)
    except (ContractError, CapReached):
        ledger.settle(held, None, "invalid response or wrong model")
        raise CapReached("the response does not establish one model and unambiguous usage") from None
    if contains_key_in_answer(key, answer):
        raise ledger.key_came_back(held, "an answer")
    try:
        if not isinstance(answer, dict):
            raise CapReached("missing response object")
        ledger.check_model(answer.get("model"))
        return answer
    except (ContractError, CapReached):
        ledger.settle(held, None, "invalid response or wrong model")
        raise CapReached("the response does not establish one model and unambiguous usage") from None


def read_error(ledger: Ledger, held: float, error: urllib.error.HTTPError, key: str) -> str:
    """What the provider said, without the key. After 401 and 403 its words are left out: providers quote
    parts of the key there. An error with the whole key ends the run."""
    try:
        said, whole = without_key(key, error.read(1 << 20))
    except (OSError, http.client.HTTPException):
        return ""
    if whole:
        raise ledger.key_came_back(held, f"an error with HTTP {error.code}")
    return "" if error.code in (401, 403) else f": {said}"[:2000]


if __name__ == "__main__":
    raise SystemExit("No budget applies to a standalone script. Use a benchmark gate with a model and a cap.")
