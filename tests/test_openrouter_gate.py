"""No model that is not listed can be called through OpenRouter, whatever a benchmark asks for."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from measurements import openrouter
from measurements.openrouter import ALLOWED, NotAllowed, check
from measurements.responses_bridge import CapReached, Ledger

URL = "https://openrouter.ai/api/v1/chat/completions"


class GateTest(unittest.TestCase):
    def test_only_listed_models_and_only_openrouter(self) -> None:
        for name in ALLOWED:
            check(URL, {"model": name})
        for name in ("claude-haiku-5.5:beta", "claude-haiku-5", "claude-sonnet-5.5", "claude-opus-5.6", "claude-fable-5.2"):
            with self.subTest(name), self.assertRaisesRegex(NotAllowed, "explicit release from Ankush"):
                check(URL, {"model": f"anthropic/{name}"})
        refused = [
            "openai/gpt-6-sol",
            "openai/gpt-6-luna",
            "google/gemini-3.8-flash",
            "meta/muse-wonder",
            "anthropic/claude-opus-5.6",
            "",
            None,
        ]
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

    def test_only_the_budgeted_model_and_output_can_reserve(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            name = "deepseek/deepseek-v4.1-flash-1214"
            ledger = Ledger(Path(folder) / "ledger", 1, 0.15, 0.6, 4096, model=name)
            body = {"model": name, "max_tokens": 4096, "messages": []}
            for override in (
                {"model": "qwen/qwen3.8-flash"},
                {"max_tokens": 4097},
                {"n": 2},
                {"max_completion_tokens": 1},
            ):
                with self.subTest(override=override), self.assertRaises((NotAllowed, CapReached)):
                    openrouter.reserve(ledger, {**body, **override})
            self.assertEqual(ledger.spent, 0)
            data, held = openrouter.reserve(ledger, body)
            self.assertIn(name.encode(), data)
            self.assertEqual(ledger.spent, held)
            with self.assertRaises(CapReached):
                openrouter.read_answer(ledger, held, b'{"model":"qwen/qwen3.8-flash"}', "sk-secret")
            self.assertEqual(ledger.spent, held)

    def test_split_answer_parts_end_the_run_before_the_answer_is_used(self) -> None:
        key = "sk-router-synthetic-0123456789"
        model = "qwen/qwen3.8-flash"
        answer = {
            "model": model,
            "choices": [
                {
                    "message": {
                        "content": [{"type": "text", "text": key[:12]}, {"type": "text", "text": key[12:]}],
                        "tool_calls": [{"function": {"arguments": [key[:12], key[12:]]}}],
                    }
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        with tempfile.TemporaryDirectory() as folder:
            ledger = Ledger(Path(folder) / "ledger", 1, 0.15, 0.47, 4096, model=model)
            held = ledger.hold(1)
            with self.assertRaisesRegex(CapReached, "sent our API key back in an answer"):
                openrouter.read_answer(ledger, held, json.dumps(answer).encode(), key)
            self.assertNotIn(key, (Path(folder) / "ledger").read_text())

    def test_duplicate_fields_in_an_answer_consume_the_hold_and_stop_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            model = "qwen/qwen3.8-flash"
            path = Path(folder) / "ledger"
            ledger = Ledger(path, 1, 0.15, 0.47, 4096, model=model)
            for raw in (
                b'{"model":"other","model":"qwen/qwen3.8-flash"}',
                b'{"model":"qwen/qwen3.8-flash","usage":{"completion_tokens":99999,"completion_tokens":0}}',
            ):
                with self.subTest(raw=raw):
                    before = ledger.spent
                    held = ledger.hold(1)
                    with self.assertRaises(CapReached):
                        openrouter.read_answer(ledger, held, raw, "sk-secret")
                    self.assertAlmostEqual(ledger.spent, before + held)

    def test_unbudgeted_script_stops_before_it_can_run(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "run.py"
            script.write_text("print('executed')")
            done = subprocess.run(
                [sys.executable, "-m", "measurements.openrouter", str(script)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("budget", done.stderr)
            self.assertEqual(done.stdout, "")


if __name__ == "__main__":
    unittest.main()
