"""SafeRetry-Bench reaches a model of OpenRouter only through its gate. The provider here is a small server."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from measurements.saferetry import gate
from measurements.saferetry import run as runner

DEEPSEEK = "deepseek/deepseek-v4.1-flash-1214"
KEY = "sk-secret"


class Provider(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.headers["Authorization"], body))  # type: ignore[attr-defined]
        answer = {
            "model": self.server.served or body["model"],  # type: ignore[attr-defined]
            "choices": [{"message": {"content": "done"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
        }
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: Any) -> None:
        pass


class GateTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.out = self.folder / "runs" / "raw.jsonl"
        self.provider: Any = HTTPServer(("127.0.0.1", 0), Provider)
        self.provider.seen, self.provider.served = [], None
        threading.Thread(target=self.provider.serve_forever, daemon=True).start()
        self.addCleanup(self.provider.server_close)
        self.addCleanup(self.provider.shutdown)
        url = f"http://127.0.0.1:{self.provider.server_port}/v1/chat/completions"
        for patch in (
            mock.patch.object(gate, "SEND_TO", url),
            mock.patch.dict(os.environ, {gate.KEY: KEY}),
            mock.patch("sys.stderr"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def run_with(self, *requests: dict[str, Any], cap: float = 1.0, model: str = "deepseek-1214", **more: Any) -> Any:
        """Starts a benchmark that sends these requests, and returns how it ended and the statuses it got."""
        statuses: list[int] = []
        self.inside: dict[str, Any] = {}

        def benchmark() -> int:
            options = dict(zip(sys.argv[1::2], sys.argv[2::2], strict=True))
            config = json.loads(Path(options["--config"]).read_text(encoding="utf-8"))
            self.inside = {"options": options, "config": config, "environment": dict(os.environ)}
            for request in requests:
                statuses.append(self.post(options["--base-url"], request))
            return 0

        ledger, out = more.get("ledger"), more.get("out", self.out)
        return gate.run(model, cap, ledger, out, ["--out", str(out)], benchmark), statuses

    def post(self, url: str, request: dict[str, Any]) -> int:
        headers = {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"}
        body = json.dumps({"model": DEEPSEEK, "messages": [], **request}).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{url}/chat/completions", body, headers)) as answer:
                return int(answer.status)
        except urllib.error.HTTPError as error:
            with error:
                return error.code

    @property
    def seen(self) -> list[Any]:
        return self.provider.seen  # type: ignore[no-any-return]

    def spent(self) -> list[dict[str, Any]]:
        lines = (self.folder / "runs.ledger.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def test_a_request_is_sent_with_the_pinned_settings_and_paid_from_the_ledger(self) -> None:
        self.assertEqual(self.run_with({"provider": {"order": ["Other"]}, "reasoning": {"effort": "high"}}), (0, [200]))
        ((key, body),) = self.seen
        self.assertEqual(key, f"Bearer {KEY}")
        self.assertEqual((body["model"], body["max_tokens"]), (DEEPSEEK, 4096))
        self.assertEqual(body["provider"], {"order": ["DeepSeek"], "allow_fallbacks": False})
        self.assertEqual(body["reasoning"], {"effort": "none"})
        self.assertEqual([record["kind"] for record in self.spent()], ["reserve", "settle"])
        self.assertAlmostEqual(self.spent()[1]["usd"], (1000 * 0.15 + 100 * 0.6) / 1e6)
        self.assertTrue((self.out.parent / ".plotarmor-budget.json").is_file())

    def test_what_a_record_says_about_the_model_is_what_was_sent(self) -> None:
        self.run_with({})
        (config,) = self.inside["config"]["models"]
        sent = self.seen[0][1]
        self.assertEqual((config["id"], config["max_tokens"]), (sent["model"], sent["max_tokens"]))
        self.assertEqual([config["provider"]], sent["provider"]["order"])
        self.assertEqual(config["reasoning"], sent["reasoning"])

    def test_the_benchmark_does_not_get_the_key(self) -> None:
        self.run_with({})
        self.assertNotIn(KEY, json.dumps(self.inside))
        self.assertEqual(os.environ[gate.KEY], KEY)  # and we have it back afterwards

    def test_another_model_is_refused_before_anything_is_sent(self) -> None:
        for other in ("openai/gpt-4o", "qwen/qwen3.8-flash", None):
            with self.subTest(model=other):
                self.assertEqual(self.run_with({"model": other}, {}), (3, [402, 402]))
        self.assertEqual((self.seen, self.spent()), ([], []))

    def test_a_fallback_model_is_refused_before_anything_is_sent(self) -> None:
        for more in ({"models": [DEEPSEEK, "openai/gpt-4o"]}, {"models": []}, {"n": 2}, {"max_completion_tokens": 9999}):
            with self.subTest(more=more):
                self.assertEqual(self.run_with(more, {}), (3, [402, 402]))
        self.assertEqual((self.seen, self.spent()), ([], []))

    def test_a_request_over_the_cap_is_refused_before_it_is_sent(self) -> None:
        most = 4096 * 0.6 / 1e6  # what the longest answer costs
        self.assertEqual(self.run_with({}, cap=most), (3, [402]))  # the question costs something as well
        self.assertEqual((self.seen, self.spent()), ([], []))

    def test_the_cap_holds_over_both_sides_and_a_new_start(self) -> None:
        guard = self.folder / "runs" / "guard.jsonl"
        self.assertEqual(self.run_with({}, {}, cap=0.003), (0, [200, 200]))
        ended, statuses = self.run_with({}, {}, {}, cap=0.003, out=guard)
        self.assertEqual((ended, statuses), (3, [200, 402, 402]))
        self.assertEqual(len(self.seen), 3)

    def test_a_run_does_not_go_on_with_another_budget(self) -> None:
        self.run_with({})
        for changed in ({"cap": 2.0}, {"ledger": self.folder / "empty.jsonl"}, {"model": "qwen"}):
            with self.subTest(changed=changed), self.assertRaisesRegex(SystemExit, "cannot go on with this budget"):
                self.run_with({}, **changed)
        self.assertEqual(len(self.seen), 1)

    def test_runs_that_no_ledger_paid_for_are_not_continued(self) -> None:
        self.out.parent.mkdir()
        self.out.write_text("{}\n", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "no budget binding"):
            self.run_with({})

    def test_an_answer_of_another_model_ends_the_run_and_counts_in_full(self) -> None:
        self.provider.served = "openai/gpt-4o"
        self.assertEqual(self.run_with({}, {}), (3, [402, 402]))
        self.assertEqual(len(self.seen), 1)
        reserved, settled = self.spent()
        self.assertEqual((settled["known"], settled["usd"]), (False, reserved["usd"]))

    def test_what_cannot_start_says_why(self) -> None:
        known = json.loads(gate.MODELS.read_text(encoding="utf-8"))
        known["opus"] = {**known["haiku"], "model": "anthropic/claude-opus-5.6"}  # only Haiku is released
        models = self.out.parent.parent / "models.json"
        models.write_text(json.dumps(known), encoding="utf-8")
        with mock.patch.object(gate, "MODELS", models), self.assertRaisesRegex(SystemExit, "explicit release"):
            self.run_with({}, model="opus")
        for model, says in (("astra", "through the bridge"), ("about", "no model"), ("x", "no model")):
            with self.subTest(model=model), self.assertRaisesRegex(SystemExit, says):
                self.run_with({}, model=model)
        with self.assertRaisesRegex(SystemExit, "outside"):
            self.run_with({}, ledger=self.out.parent / "ledger.jsonl")
        with self.assertRaisesRegex(SystemExit, "--config, --base-url comes from the pinned"):
            options = ["--out", str(self.out), "--config=mine.json", "--base-url", "https://openrouter.ai/api/v1"]
            gate.run("deepseek-1214", 1.0, None, self.out, options, self.fail)
        with mock.patch.dict(os.environ):
            del os.environ[gate.KEY]
            with self.assertRaisesRegex(SystemExit, f"set {gate.KEY}"):
                self.run_with({})
        self.assertEqual(self.seen, [])


class CommandTest(unittest.TestCase):
    def main(self, *options: str, benchmark: Callable[[], int] = lambda: 0) -> int:
        with (
            mock.patch.object(runner, "load", return_value=SimpleNamespace(main=benchmark)),
            mock.patch.object(sys, "argv", ["run.py", "--repo", "their-checkout", *options]),
            mock.patch("sys.stderr"),
        ):
            return runner.main()

    def test_a_model_goes_through_the_gate(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(gate, "run", return_value=3) as through:
            out = str(Path(folder, "raw.jsonl"))
            self.assertEqual(self.main("--model", "deepseek-1214", "--cap-usd", "20", "--out", out, "--reps", "2"), 3)
            theirs = ["--out", out, "--reps", "2"]
            self.assertEqual(through.call_args.args[:5], ("deepseek-1214", 20.0, None, Path(out), theirs))

    def test_a_model_without_a_cap_does_not_start(self) -> None:
        for options in (["--model", "deepseek-1214"], ["--cap-usd", "5"], ["--ledger", "l"]):
            with self.assertRaises(SystemExit):
                self.main(*options, "--out", "raw.jsonl", benchmark=self.fail)

    def test_a_side_without_plotarmor_does_not_go_on_in_the_file_of_the_other(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder, "guard.jsonl")
            out.write_text(json.dumps({"plotarmor": {}}) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "holds runs with PlotArmor"):
                self.main("--model", "deepseek-1214", "--cap-usd", "5", "--out", str(out), benchmark=self.fail)


if __name__ == "__main__":
    unittest.main()
