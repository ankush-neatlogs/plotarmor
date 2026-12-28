"""No model that is not listed can be called through OpenRouter, whatever a benchmark asks for."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from measurements.openrouter import ALLOWED, NotAllowed, check

URL = "https://openrouter.ai/api/v1/chat/completions"
SCRIPT = """
import sys
from openai import OpenAI
client = OpenAI(base_url="https://openrouter.ai/api/v1", api_key="synthetic", max_retries=0)
try:
    client.chat.completions.create(model=sys.argv[1], messages=[], extra_body={"models": sys.argv[2:]})
except Exception as exc:
    print("taken for a passing failure", exc)
"""


class GateTest(unittest.TestCase):
    def test_only_listed_models_and_only_openrouter(self) -> None:
        for name in ALLOWED - {"anthropic/claude-haiku-5.5"}:
            check(URL, {"model": name})
        with self.assertRaises(NotAllowed):
            check(URL, {"model": "anthropic/claude-haiku-5.5"})
        refused = ["openai/gpt-6-sol", "openai/gpt-6-luna", "google/gemini-3.8-flash", "meta/muse-wonder", "anthropic/claude-opus-5.6", "", None]
        for model in refused:
            with self.subTest(model), self.assertRaises(NotAllowed):
                check(URL, {"model": model})
        for url in ("http://openrouter.ai/api/v1", "https://openrouter.ai.example.com/v1", "http://127.0.0.1:18765/v1"):
            with self.subTest(url), self.assertRaises(NotAllowed):
                check(url, {"model": "deepseek/deepseek-v4.1-flash"})

    def test_fallbacks_multiple_completions_and_output_overrides_are_refused(self) -> None:
        model = "deepseek/deepseek-v4.1-flash-1214"
        cases = (
            {"models": ["deepseek/deepseek-v4.1-flash"]},
            {"n": 2},
            {"max_completion_tokens": 8192},
            {"max_output_tokens": 8192},
            {"max_tokens": 8192},
        )
        for extra in cases:
            with self.subTest(extra), self.assertRaises(NotAllowed):
                check(URL, {"model": model, **extra}, output_limit=4096)
        check(URL, {"model": model, "n": 1, "max_tokens": 4096}, output_limit=4096)
        with self.assertRaises(NotAllowed):
            check(URL, {"model": model}, output_limit=4096)
        with self.assertRaises(NotAllowed):
            check(URL, {"model": model, "max_tokens": 4096}, output_limit=2048)

    @unittest.skipUnless(importlib.util.find_spec("openai"), "needs the openai package")
    def test_the_script_of_a_benchmark_cannot_get_around_it(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "run.py"
            script.write_text(SCRIPT)
            for models in (["openai/gpt-6-sol"], ["deepseek/deepseek-v4.1-flash", "google/gemini-3.8-flash"]):
                with self.subTest(models):
                    done = subprocess.run([sys.executable, "-m", "measurements.openrouter", str(script), *models], capture_output=True, text=True, timeout=60)
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn("NotAllowed", done.stderr)
                    self.assertEqual(done.stdout, "")


if __name__ == "__main__":
    unittest.main()
