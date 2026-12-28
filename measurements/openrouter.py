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


class NotAllowed(BaseException):
    """Not an Exception: a benchmark would take that for a passing failure and try again."""


def check(url: str, body: Any) -> None:
    """Raises unless this request goes to OpenRouter for a listed model, and for no other as a fallback."""
    address = urlsplit(url)
    if (address.scheme, address.hostname) != ("https", "openrouter.ai"):
        raise NotAllowed(f"this gate only leads to OpenRouter, not to {address.hostname}")
    given = body if isinstance(body, dict) else {}
    wanted = [given.get("model"), *(given.get("models") or ())]
    if refused := [name for name in wanted if name not in ALLOWED]:
        raise NotAllowed(f"not allowed through OpenRouter without the user's yes: {refused}")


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
