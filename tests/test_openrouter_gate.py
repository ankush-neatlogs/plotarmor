"""No model that is not listed can be called through OpenRouter."""

from __future__ import annotations

import unittest

from measurements.openrouter import ALLOWED, NotAllowed, check

URL = "https://openrouter.ai/api/v1/chat/completions"


class GateTest(unittest.TestCase):
    def test_only_listed_models_and_only_openrouter(self) -> None:
        for name in ALLOWED:
            check(URL, {"model": name})
        refused = [
            "openai/gpt-6-sol",
            "google/gemini-3.8-flash",
            "meta/muse-wonder",
            "",
            None,
        ]
        for model in refused:
            with self.subTest(model), self.assertRaises(NotAllowed):
                check(URL, {"model": model})
        for url in ("http://openrouter.ai/api/v1", "https://openrouter.ai.example.com/v1", "http://127.0.0.1:18765/v1"):
            with self.subTest(url), self.assertRaises(NotAllowed):
                check(url, {"model": "deepseek/deepseek-v4.1-flash"})

    def test_fallbacks_and_multiple_completions_are_refused(self) -> None:
        model = "deepseek/deepseek-v4.1-flash-1214"
        for body in (
            {"model": model, "models": ["qwen/qwen3.8-flash"]},
            {"model": model, "n": 2},
        ):
            with self.subTest(body=body), self.assertRaises(NotAllowed):
                check(URL, body)


if __name__ == "__main__":
    unittest.main()
