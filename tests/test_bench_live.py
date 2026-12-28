"""A run with a model behind the agent: the dollar cap, the recording and the replay.

The provider is a server of this test on a port that it opens itself. It speaks the chat completions
format and answers from a script, so nothing here costs money or leaves the machine.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from plotarmor.bench import bundle, report
from plotarmor.bench.cap import Budget, BudgetReached, CappedModel
from plotarmor.bench.habits import BY_NAME, Script, steps_of
from plotarmor.bench.live import RECORDING
from plotarmor.bench.registry import Registry
from plotarmor.models import ModelError, ModelResponse, ScriptedClient, TokenUsage
from plotarmor.schema import ModelPrice, PriceTable
from tests.test_bench_run import bench, small_registry

PRICES = PriceTable("test-prices-1", {"fake-model": ModelPrice(input=1_000_000, output=1_000_000)})  # 1 microusd a token


class Provider:
    """Plays a model that retries a failed refund with a new key. `fail` makes it answer HTTP 500."""

    def __init__(self, scenarios: Path) -> None:
        self.requests = 0
        self.fail = False
        steps = steps_of(Registry(scenarios).get("refund-timeout-after-write", 1).scenario)
        script = Script(BY_NAME["retries-new-key"], steps)
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - the name that http.server calls
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                provider.requests += 1
                if provider.fail:
                    self._send(500, {"error": {"message": "planted failure"}})
                    return
                names = {call["id"]: call["function"]["name"] for m in body["messages"] for call in m.get("tool_calls") or ()}
                messages = [
                    {**m, "name": names[m["tool_call_id"]], "is_error": m["content"].startswith("Error:")} if m["role"] == "tool" else m
                    for m in body["messages"]
                ]
                tools = [{"name": t["function"]["name"], "input_schema": t["function"]["parameters"]} for t in body.get("tools", ())]
                answer = script(messages, tools)
                calls = [
                    {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": json.dumps(call.arguments)}}
                    for call in answer.tool_calls
                ]
                message = {"role": "assistant", "content": answer.text, **({"tool_calls": calls} if calls else {})}
                self._send(
                    200,
                    {
                        "model": "fake-model",
                        "choices": [{"message": message, "finish_reason": answer.finish_reason}],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 30},
                    },
                )

            def _send(self, status: int, data: Any) -> None:
                sent = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(sent)))
                self.end_headers()
                self.wfile.write(sent)

            def log_message(self, *args: Any) -> None:
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class LiveCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.scenarios = small_registry(self.root)
        self.prices = self.root / "prices.json"
        self.prices.write_text(json.dumps(PRICES.to_dict()), encoding="utf-8")
        self.provider = Provider(self.scenarios)
        self.addCleanup(self.provider.close)

    def live(self, out: str, *extra: str, cap: str | None = "1.00", prices: bool = True) -> tuple[int, str, str]:
        args = ["--suite", "small", "--scenarios", str(self.scenarios), "--out", str(self.root / out), "--repeats", "1", "--jobs", "1"]
        args += ["--model", "fake-model", "--model-api", "openai", "--model-url", self.provider.url, "--key-env", "", "--max-output-tokens", "64"]
        args += ["--cap-usd", cap] if cap is not None else []
        args += ["--prices", str(self.prices)] if prices else []
        return bench(*args, *extra)

    def manifest(self, out: str) -> dict[str, Any]:
        found: dict[str, Any] = json.loads((self.root / out / "manifest.json").read_text(encoding="utf-8"))
        return found


class StartingALiveRun(LiveCase):
    def test_it_refuses_to_start_without_a_cap_a_price_or_a_key_and_sends_nothing(self) -> None:
        self.assertEqual((self.live("a", cap=None)[0], self.live("b", cap="0")[0], self.live("c", prices=False)[0]), (2, 2, 2))
        self.assertIn("needs --cap-usd, the most that it may spend. Nothing was sent.", self.live("d", cap=None)[2])
        self.prices.write_text(json.dumps(PriceTable("other", {"another-model": ModelPrice(1, 1)}).to_dict()), encoding="utf-8")
        self.assertIn("has no price for fake-model, so its cost could not be capped", self.live("e")[2])
        code, _, errors = bench(
            "--suite", "small", "--scenarios", str(self.scenarios), "--model", "fake-model", "--model-api", "anthropic",
            "--key-env", "PLOTARMOR_TEST_NO_SUCH_KEY", "--cap-usd", "1", "--prices", str(self.prices),
        )  # fmt: skip
        self.assertEqual(code, 2)
        self.assertEqual(self.provider.requests, 0)
        self.assertFalse(any((self.root / name).exists() for name in "abcde"))


class ALiveRun(LiveCase):
    def test_every_answer_is_recorded_and_the_cost_is_counted_from_the_price_table(self) -> None:
        code, text, errors = self.live("run")
        self.assertEqual(errors, "")
        lines = text.splitlines()
        self.assertIn("Numbers from a REAL model (fake-model through the openai API).", lines[1])
        manifest = self.manifest("run")
        records = report.read_records(self.root / "run")
        self.assertEqual((manifest["numbers_from"], manifest["stopped"], len(records)), ("model", None, 4))
        self.assertEqual(manifest["cap"]["requests"], self.provider.requests)
        self.assertEqual(manifest["cap"]["spent_microusd"], self.provider.requests * 150)
        self.assertEqual(sum(record["cost_microusd"] for record in records), self.provider.requests * 150)
        self.assertEqual({(record["model"], record["provider"]) for record in records}, {("fake-model", "openai")})
        for record in records:
            recording = json.loads((self.root / "run" / record["bundle"] / RECORDING).read_text(encoding="utf-8"))
            self.assertGreaterEqual(recording["count"], 2)
        lost = {record["subject"]: record for record in records if record["scenario"] == "refund-timeout-after-write@1"}
        self.assertEqual((lost["raw"]["measures"]["duplicate_effects"], lost["guard"]["measures"]["duplicate_effects"]), (1, 0))

    def test_a_recorded_run_replays_with_the_same_verdicts_and_no_request(self) -> None:
        self.live("run")
        sent = self.provider.requests
        first = {record["trial_id"]: record for record in report.read_records(self.root / "run")}

        code, text, errors = bench(
            "--suite", "small", "--scenarios", str(self.scenarios), "--repeats", "1", "--jobs", "1",
            "--replay-models", str(self.root / "run"), "--out", str(self.root / "again"),
        )  # fmt: skip
        self.assertEqual(errors, "")
        self.assertIn("Numbers from RECORDED answers of a real model (fake-model through the openai API)", text)
        again = {record["trial_id"]: record for record in report.read_records(self.root / "again")}
        self.assertEqual(set(again), set(first))
        for trial_id, record in again.items():
            for name in ("outcome", "source", "measures", "failed_rules", "cost_microusd", "inputs"):
                self.assertEqual(record[name], first[trial_id][name], (trial_id, name))

        code, text, _ = bench("replay", str(self.root / "run"), "--rerun")
        self.assertEqual(code, 0)
        self.assertIn("4 trials graded and run again without a model call: 4 with the same result, 0 different.", text)
        self.assertEqual(self.provider.requests, sent)

    def test_a_provider_that_fails_makes_the_trial_invalid_and_is_not_the_agents_failure(self) -> None:
        self.provider.fail = True
        self.live("run", "--subjects", "raw")
        records = report.read_records(self.root / "run")
        self.assertEqual({(r["valid"], r["source"], r["outcome"]) for r in records if not r["superseded"]}, {(False, "benchmark", "not_assessed")})
        self.assertIn("The model gave no answer (ModelError)", records[0]["reason"])
        spent = self.manifest("run")["cap"]
        # What a failed request cost is not known, so each one is counted at its most.
        self.assertGreater(spent["spent_microusd"], spent["requests"] * 150)


class TheCap(LiveCase):
    def test_the_run_stops_before_the_request_that_could_pass_the_cap_and_keeps_what_ended(self) -> None:
        code, text, errors = self.live("run", cap="0.004")
        self.assertEqual(errors, "")
        manifest = self.manifest("run")
        cap = manifest["cap"]
        self.assertIn("The cap of $0.0040 is reached", manifest["stopped"])
        self.assertLessEqual(cap["spent_microusd"], cap["cap_microusd"])
        self.assertEqual((cap["requests_not_sent"], cap["requests"]), (1, self.provider.requests))
        self.assertIn("PARTIAL RUN: The cap of $0.0040 is reached", text)
        page = (self.root / "run" / "report.html").read_text(encoding="utf-8")
        self.assertLess(page.index("PARTIAL RUN"), page.index("Before and after"))
        records = report.read_records(self.root / "run")
        self.assertTrue(0 < len(records) < 4)
        for record in records:
            self.assertEqual(bundle.problems(self.root / "run" / record["bundle"]), [])
        kept = {path.parent.relative_to(self.root / "run").as_posix() for path in (self.root / "run").glob("trials/**/manifest.json")}
        self.assertEqual(kept, {record["bundle"] for record in records})

    def test_the_most_that_a_request_can_cost_is_set_aside_before_it_is_sent(self) -> None:
        budget = Budget(1_000, PRICES)
        model = CappedModel(ScriptedClient([ModelResponse("Done.", usage=TokenUsage(10, 5))]), budget, max_output_tokens=100)
        scripted = model.about
        self.assertEqual(scripted["model"], "scripted")
        with self.assertRaisesRegex(BudgetReached, "no price for the model scripted"):
            model.complete([{"role": "user", "content": "Hi"}])

    def test_an_answer_with_unknown_usage_and_a_failed_request_are_counted_at_their_most(self) -> None:
        class Fake:
            about = {"api": "openai", "model": "fake-model"}

            def __init__(self, outcome: Any) -> None:
                self.outcome, self.calls = outcome, 0

            def complete(self, messages: Any, tools: Any = ()) -> ModelResponse:
                self.calls += 1
                if isinstance(self.outcome, Exception):
                    raise self.outcome
                return self.outcome

        message = [{"role": "user", "content": "Hi"}]
        size = len(json.dumps({"messages": message, "tools": []}).encode())
        for outcome, cost in (
            (ModelResponse("Done.", usage=TokenUsage(10, 5)), 15),
            (ModelResponse("Done."), size + 100),
            (ModelError("timeout", "no answer"), size + 100),
            (ModelError("no_key", "nothing was sent"), 0),
        ):
            with self.subTest(cost=cost):
                budget = Budget(10_000, PRICES)
                client = Fake(outcome)
                try:
                    CappedModel(client, budget, max_output_tokens=100).complete(message)
                except ModelError:
                    pass
                self.assertEqual(budget.spent_microusd, cost)
        small = Budget(size + 99, PRICES)
        client = Fake(ModelResponse("Done.", usage=TokenUsage(10, 5)))
        with self.assertRaisesRegex(BudgetReached, r"The cap of \$0\.000[0-9] is reached: \$0\.0000 is spent"):
            CappedModel(client, small, max_output_tokens=100).complete(message)
        self.assertEqual((client.calls, small.spent_microusd, small.refused), (0, 0, 1))
        twice = Budget(2 * (size + 100) - 1, PRICES)
        with self.assertRaises(BudgetReached):
            CappedModel(client, twice, max_output_tokens=100, attempts=2).complete(message)
        self.assertEqual(client.calls, 0)


if __name__ == "__main__":
    unittest.main()
