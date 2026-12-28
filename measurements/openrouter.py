"""The models that this project may call through OpenRouter, and a gate for benchmarks of others.

    OPENAI_API_KEY=... python -m measurements.openrouter repo/run.py --config ...

The gate replaces `openai.OpenAI` before the benchmark starts, so a model that is not listed is refused
whatever a configuration file of the benchmark says. A new name needs the user's yes first (BENCH-083).
"""

from __future__ import annotations

import os
import runpy
import sys
from typing import Any
from urllib.parse import urlsplit

ALLOWED = frozenset(
    {
        "deepseek/deepseek-v4.1-flash-1214",
        "deepseek/deepseek-v4.1-flash",
        "anthropic/claude-haiku-5.5",
        "qwen/qwen3.8-flash",
    }
)
CLAUDE_PREFIX = "anthropic/claude-"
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
    if isinstance(model, str) and model.startswith(CLAUDE_PREFIX):
        raise NotAllowed("Claude calls are held until the coordinator releases them")
    if model not in ALLOWED:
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


def main() -> None:
    import openai  # the benchmark's own dependency, not one of PlotArmor

    def gated(real: Any) -> Any:
        class Gated(real):  # type: ignore[misc]
            def _build_request(self, options: Any, **more: Any) -> Any:
                body = {**(options.json_data or {}), **(options.extra_json or {})}
                check(str(self._prepare_url(options.url)), body)
                return super()._build_request(options, **more)

        return Gated

    openai.OpenAI, openai.AsyncOpenAI = gated(openai.OpenAI), gated(openai.AsyncOpenAI)  # type: ignore[misc]
    script = sys.argv[1]
    sys.argv = sys.argv[1:]
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
