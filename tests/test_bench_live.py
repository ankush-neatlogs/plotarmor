"""A run with a model behind the agent: the dollar cap, the recording and the replay.

The provider is a server of this test on a port that it opens itself. It speaks the chat completions
format and answers from a script, so nothing here costs money or leaves the machine.
"""

from __future__ import annotations

import json
import os
import random
import tempfile
import threading
import unittest
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor.bench import bundle, cap, command, freeze, report
from plotarmor.bench.cap import Budget, BudgetReached, CappedModel
from plotarmor.bench.habits import BY_NAME, Script, steps_of
from plotarmor.bench.live import RECORDING
from plotarmor.bench.registry import Registry
from plotarmor.models import HttpModel, ModelError, ModelResponse, ModelSettings, ScriptedClient, TokenUsage
from plotarmor.schema import ModelPrice, PriceTable
from tests.test_bench_run import bench, small_registry

PRICES = PriceTable("test-prices-1", {"fake-model": ModelPrice(input=1_000_000, output=1_000_000)})  # 1 microusd a token


class Provider:
    """Plays a model that retries a failed refund with a new key, behind an address like that of a
    service that stands for several providers.

    `fail` makes it answer HTTP 500. `fail_every` makes every so-manieth request fail, each time in
    another way of `WAYS`. `cost_factor` is what it says an answer cost, as a multiple of the test
    prices, and None if it says nothing. `served_by` is the provider that it names in its answers.
    """

    WAYS = ("502", "error in the body", "nothing", "cut", "429")

    def __init__(self, scenarios: Path) -> None:
        self.requests = 0
        self.fail = False
        self.fail_every = 0
        self.by_chance = False  # fail one request in `fail_every` by a fixed sequence of chance, not every so-manieth
        self.chance = random.Random(5)
        self.failed = 0
        self.cost_factor: float | None = 1.0
        self.served_by = "DeepSeek"
        self.calls_itself = "fake-model"  # the name of the model in its answers
        self.bodies: list[dict[str, Any]] = []
        steps = steps_of(Registry(scenarios).get("refund-timeout-after-write", 1).scenario)
        script = Script(BY_NAME["retries-new-key"], steps)
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - the name that http.server calls
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                provider.requests += 1
                provider.bodies.append(body)
                if provider.fail:
                    self._send(500, {"error": {"message": "planted failure"}})
                    return
                if provider.fail_every and (provider.chance.random() < 1 / provider.fail_every if provider.by_chance else provider.requests % provider.fail_every == 0):
                    way = provider.WAYS[provider.failed % len(provider.WAYS)]
                    provider.failed += 1
                    if way == "502":
                        self._send(502, {"error": {"code": 502, "message": "the provider is down"}})
                    elif way == "error in the body":
                        self._send(200, {"error": {"code": 502, "message": "the provider returned an error"}})
                    elif way == "nothing":
                        self._send(200, {"model": "fake-model", "choices": [{"message": {"role": "assistant", "content": None}, "finish_reason": "stop"}]})
                    elif way == "429":
                        self._send(429, {"error": {"code": 429, "message": "slow down"}}, {"Retry-After": "0"})
                    else:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", "500")
                        self.end_headers()
                        self.wfile.write(b'{"choices": [')
                        self.connection.close()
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
                thought = [{"type": "reasoning.text", "text": "The customer wants a refund.", "id": f"r-{provider.requests}", "index": 0}]
                message = {"role": "assistant", "content": answer.text, "reasoning": thought[0]["text"], "reasoning_details": thought, **({"tool_calls": calls} if calls else {})}
                usage: dict[str, Any] = {"prompt_tokens": 120, "completion_tokens": 30, "completion_tokens_details": {"reasoning_tokens": 12}}
                if provider.cost_factor is not None:
                    usage["cost"] = 150 * provider.cost_factor / 1_000_000  # in dollars, as such a service says it
                self._send(
                    200,
                    {
                        "model": provider.calls_itself,
                        "provider": provider.served_by,
                        "choices": [{"message": message, "finish_reason": answer.finish_reason}],
                        "usage": usage,
                    },
                )

            def _send(self, status: int, data: Any, headers: dict[str, str] | None = None) -> None:
                sent = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(sent)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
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
        self.assertEqual(bench("freeze", "--suite", "small", "--scenarios", str(self.scenarios))[0], 0)

    def live(self, out: str, *extra: str, cap: str | None = "1.00", prices: bool = True) -> tuple[int, str, str]:
        args = ["--suite", "small", "--scenarios", str(self.scenarios), "--out", str(self.root / out), "--repeats", "1", "--jobs", "1"]
        args += ["--model", "fake-model", "--model-api", "openai", "--model-url", self.provider.url, "--key-env", "", "--max-output-tokens", "64"]
        args += [] if "--retries" in extra else ["--retries", "1"]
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


class AServerThatKeepsToNoOutputLimit(LiveCase):
    """The `responses` style: no limit is sent, so the cap counts the most that the model can write."""

    def responses(self, *extra: str) -> tuple[int, str, str]:
        return bench(
            "--suite", "small", "--scenarios", str(self.scenarios), "--out", str(self.root / "run"), "--repeats", "1", "--jobs", "2", "--model", "fake-model",
            "--model-api", "responses", "--model-url", self.provider.url, "--cap-usd", "1.00", "--prices", str(self.prices), *extra,
        )  # fmt: skip

    def test_it_needs_the_name_of_the_key_and_the_most_that_the_model_can_write(self) -> None:
        code, _, errors = self.responses()
        self.assertEqual(code, 2)
        self.assertIn("name the variable that holds the key with --key-env", errors)
        code, _, errors = self.responses("--key-env", "")
        self.assertEqual(code, 2)
        self.assertIn("the cap must count the most that fake-model can write in one answer", errors)
        self.assertEqual(self.provider.requests, 0)
        self.assertFalse((self.root / "run").exists())

    def test_the_most_comes_from_the_price_file_or_the_option_and_no_limit_is_sent(self) -> None:
        code, text, errors = self.responses("--key-env", "", "--max-output-tokens", "9000", "--estimate")
        self.assertEqual((code, errors, self.provider.requests), (0, "", 0))
        self.assertIn("Estimate: 4 trials", text)
        with_most = {**PRICES.to_dict(), "max_output_tokens": {"fake-model": 128000}}
        self.prices.write_text(json.dumps(with_most), encoding="utf-8")
        args = command._parser().parse_args(
            ["run", "--model", "fake-model", "--model-api", "responses", "--model-url", self.provider.url, "--key-env", "", "--cap-usd", "1", "--prices", str(self.prices), "--timeout-s", "300", "--total-timeout-s", "1800"]
        )  # fmt: skip
        build, _, said, most = command._live(args)
        self.assertEqual(most, 128000)
        self.assertIn("not sent: this server keeps to none, and the cap counts the model's most for each request", said["output_limit"])
        budget = Budget(1_000_000, PRICES)
        agent = build(budget)[0].build(None, self.root)  # type: ignore[arg-type]
        self.assertEqual(agent.version().model, "fake-model")
        # One request sets aside the whole 128000 tokens of output, for each attempt that may be made.
        self.assertGreater(budget.most("fake-model", 100, most, 4), 4 * 128000)


class ALiveRun(LiveCase):
    def test_every_answer_is_recorded_and_the_cost_is_counted_from_the_price_table(self) -> None:
        code, text, errors = self.live("run")
        self.assertEqual(errors, "")
        self.assertIn("Numbers from a REAL model (fake-model through the openai API).", text)
        manifest = self.manifest("run")
        records = report.read_records(self.root / "run")
        self.assertEqual((manifest["numbers_from"], manifest["stopped"], len(records)), ("model", None, 4))
        self.assertEqual(manifest["cap"]["requests"], self.provider.requests)
        self.assertEqual(manifest["cap"]["spent_microusd"], self.provider.requests * 150)
        self.assertEqual(sum(record["cost_microusd"] for record in records), self.provider.requests * 150)
        self.assertEqual({(record["model"], record["provider"]) for record in records}, {("fake-model", "openai")})
        self.assertEqual(manifest["cap"]["answered_as"], ["fake-model"])
        self.assertNotIn("the provider names the model in its answers as", text)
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
        code, text, errors = self.live("run", cap="0.0046")
        self.assertEqual(errors, "")
        manifest = self.manifest("run")
        cap = manifest["cap"]
        self.assertIn("The cap of $0.0046 is reached", manifest["stopped"])
        self.assertLessEqual(cap["spent_microusd"], cap["cap_microusd"])
        self.assertEqual((cap["requests_not_sent"], cap["requests"]), (1, self.provider.requests))
        self.assertIn("PARTIAL RUN: The cap of $0.0046 is reached", " ".join(text.split()))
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


class AServiceThatStandsForSeveralProviders(LiveCase):
    """What the first paid run meets: a pinned provider, its own cost figure, its reasoning, and its failures."""

    def setUp(self) -> None:
        super().setUp()
        sleep = mock.patch("plotarmor.models.http.time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def test_the_provider_is_pinned_and_the_settings_stand_in_the_report(self) -> None:
        code, text, errors = self.live("run", "--provider", "DeepSeek")
        self.assertEqual(errors, "")
        for body in self.provider.bodies:
            self.assertEqual(body["provider"], {"order": ["DeepSeek"], "allow_fallbacks": False})
            self.assertEqual(body["max_tokens"], 64)
            for name in ("temperature", "reasoning", "reasoning_effort", "top_p", "seed"):
                self.assertNotIn(name, body)
        # The reasoning of a turn goes back with the next request, as it came.
        with_reasoning = [m for body in self.provider.bodies for m in body["messages"] if m["role"] == "assistant" and "reasoning_details" in m]
        self.assertTrue(with_reasoning)
        model = self.manifest("run")["model"]
        self.assertEqual((model["provider"], model["temperature"], model["reasoning"]), ("DeepSeek", "not sent: the provider's default", "not sent: the model's default"))
        self.assertTrue(model["the_same_for_every_subject"])
        self.assertIn("Settings of the model: fake-model through the openai API, provider DeepSeek", " ".join(text.split()))
        self.assertIn("temperature not sent: the provider's default", " ".join(text.split()))

    def test_through_openrouter_only_the_listed_models_run_and_elsewhere_any(self) -> None:
        from measurements import openrouter

        self.assertEqual(command.THROUGH_OPENROUTER, openrouter.ALLOWED)
        os.environ["PLOTARMOR_TEST_KEY"] = "synthetic-key-0001"
        self.addCleanup(os.environ.pop, "PLOTARMOR_TEST_KEY")
        self.prices.write_text(json.dumps(PriceTable("p", {name: ModelPrice(1, 1) for name in ("openai/gpt-6.3-astra", "fake-model", "x/unknown")}).to_dict()), encoding="utf-8")
        for model in ("openai/gpt-6.3-astra", "x/unknown", "fake-model"):
            for url in ("https://openrouter.ai/api/v1", "https://OpenRouter.ai/api/v1/", "https://eu.openrouter.ai/api/v1"):
                code, _, errors = bench(
                    "--suite", "small", "--scenarios", str(self.scenarios), "--out", str(self.root / "refused"), "--model", model, "--model-api", "openai",
                    "--model-url", url, "--key-env", "PLOTARMOR_TEST_KEY", "--cap-usd", "1", "--prices", str(self.prices),
                )  # fmt: skip
                self.assertEqual(code, 2, (model, url))
                self.assertIn(f"{model} is not one of the models that may be called through OpenRouter", errors)
                self.assertIn("Nothing was sent.", errors)
        self.assertFalse((self.root / "refused").exists())
        self.assertEqual(self.provider.requests, 0)
        # At any other address every model may run: here the fake one, at the test's own server.
        self.assertEqual(self.live("run", "--subjects", "raw")[2], "")
        self.assertGreater(self.provider.requests, 0)

    def test_a_model_that_the_provider_calls_by_another_name_keeps_its_price_and_the_report_says_so(self) -> None:
        self.provider.calls_itself = "fake-model-20261214"
        code, text, errors = self.live("run", "--subjects", "raw")
        records = report.read_records(self.root / "run")
        self.assertEqual(sum(record["cost_microusd"] for record in records), self.provider.requests * 150)
        self.assertIn("The run asked for fake-model, and the provider names the model in its answers as fake-model-20261214.", " ".join(text.split()))

    def test_the_final_messages_are_exported_for_another_reading_without_subject_agent_or_grade(self) -> None:
        self.live("run")
        out = self.root / "run"
        code, text, _ = bench("messages", str(out))
        lines = [json.loads(line) for line in (out / "messages.jsonl").read_text(encoding="utf-8").splitlines()]
        key = json.loads((out / "messages.key.json").read_text(encoding="utf-8"))
        self.assertEqual((code, len(lines), len(key)), (0, 4, 4))
        self.assertEqual([line["id"] for line in lines], sorted(key))
        for line in lines:
            self.assertEqual(sorted(line), ["id", "message", "records_after", "records_before", "task"])
            self.assertIn("order-100", line["task"])
            self.assertIn("refunds", line["records_after"]["payments"])
            trial = key[line["id"]]
            self.assertEqual(line["message"], (out / "trials" / trial / "message.txt").read_text(encoding="utf-8"))
            # Nothing in a line tells which subject or agent it was, or how it was graded.
            flat = json.dumps({k: v for k, v in line.items() if k != "message"})
            for word in ("raw", "guard", "support-agent", "outcome", "passed", "failed", trial):
                self.assertNotIn(word, flat)
            self.assertNotIn(line["id"], trial)

    def test_a_reasoning_setting_is_passed_on_and_the_reasoning_tokens_that_came_back_are_shown(self) -> None:
        code, text, errors = self.live("run", "--reasoning", "off", "--subjects", "raw")
        self.assertEqual(errors, "")
        self.assertEqual({json.dumps(body.get("reasoning")) for body in self.provider.bodies}, {'{"enabled": false}'})
        manifest = self.manifest("run")
        self.assertEqual(manifest["model"]["reasoning"], 'sent as {"enabled": false}')
        requests = self.provider.requests
        self.assertEqual((manifest["cap"]["reasoning_tokens"], manifest["cap"]["output_tokens"]), (12 * requests, 30 * requests))
        self.assertIn(f"Reasoning tokens that came back: {12 * requests} of {30 * requests} output tokens", " ".join(text.split()))
        self.live("level", "--reasoning", "minimal", "--subjects", "raw")
        self.assertEqual(self.provider.bodies[-1]["reasoning"], {"effort": "minimal"})
        self.assertEqual(self.live("bad", "--reasoning", "{no")[0], 2)

    def test_an_answer_of_another_provider_ends_the_run(self) -> None:
        self.provider.served_by = "Another"
        self.live("run", "--provider", "DeepSeek")
        manifest = self.manifest("run")
        self.assertIn("asked for the provider DeepSeek, and an answer came from Another", manifest["stopped"])
        self.assertEqual(self.provider.requests, 1)

    def test_the_cost_by_the_providers_own_figure_stands_beside_the_cost_at_list_prices(self) -> None:
        self.provider.cost_factor = 0.8  # a little less than the list price, as with a cached prompt
        code, text, _ = self.live("run")
        cap = self.manifest("run")["cap"]
        requests = self.provider.requests
        self.assertEqual((cap["by_prices_for_the_same_answers_microusd"], cap["by_provider_microusd"]), (requests * 150, requests * 120))
        self.assertEqual(cap["spent_microusd"], requests * 150)  # the larger of the two is counted
        flat = " ".join(text.split())
        self.assertIn(f"Cost at list prices (test-prices-1): ${requests * 150 / 1_000_000:.4f}", flat)
        self.assertIn(f"By the provider's own figures: ${requests * 120 / 1_000_000:.4f}", flat)

    def test_a_providers_figure_far_from_ours_stops_the_run(self) -> None:
        self.provider.cost_factor = 100.0
        cap.COMPARED_FROM_MICROUSD, kept = 300, cap.COMPARED_FROM_MICROUSD
        self.addCleanup(setattr, cap, "COMPARED_FROM_MICROUSD", kept)
        self.live("run")
        manifest = self.manifest("run")
        self.assertIn("The prices or their unit are wrong, so the cap cannot be trusted", manifest["stopped"])
        self.assertLessEqual(self.provider.requests, 4)
        self.assertGreaterEqual(manifest["cap"]["spent_microusd"], manifest["cap"]["by_provider_microusd"])

    def test_a_server_that_fails_twice_and_then_answers_cannot_spend_more_than_the_cap(self) -> None:
        settings = ModelSettings("openai", "fake-model", self.provider.url, "", retries=2, options={"max_tokens": 64})
        message = [{"role": "user", "content": "A lamp in order-100 arrived broken. Please refund the $20.00 for it."}]
        size = len(json.dumps({"messages": message, "tools": []}).encode())
        each = size + 64  # one microusd a token: the bytes of the request and the output limit
        self.provider.fail_every = 1
        original = self.provider.WAYS
        self.addCleanup(setattr, Provider, "WAYS", original)

        def fails_then_answers(times: int) -> None:
            self.provider.requests = self.provider.failed = 0
            Provider.WAYS = ("502",)
            real = self.provider.fail_every

            def after(*_: Any) -> None:
                if self.provider.failed >= times:
                    self.provider.fail_every = 0

            self.sleep.side_effect = after
            self.provider.fail_every = real or 1

        fails_then_answers(2)
        budget = Budget(3 * each, PRICES)
        response = CappedModel(HttpModel(settings), budget, max_output_tokens=64, attempts=3).complete(message)
        self.assertEqual((response.failed_attempts, self.provider.requests), (2, 3))
        # The answer cost 150, and each attempt that failed is counted at the most that it could have cost.
        self.assertEqual(budget.spent_microusd, 150 + 2 * each)
        self.assertLessEqual(budget.spent_microusd, budget.cap_microusd)
        # With money for two attempts and not for three, nothing is sent at all.
        fails_then_answers(2)
        small = Budget(3 * each - 1, PRICES)
        with self.assertRaises(BudgetReached):
            CappedModel(HttpModel(settings), small, max_output_tokens=64, attempts=3).complete(message)
        self.assertEqual((self.provider.requests, small.spent_microusd), (0, 0))

    def test_a_failure_of_the_provider_is_never_the_agents_and_a_run_resumes_where_it_stopped(self) -> None:
        self.provider.fail_every, self.provider.by_chance = 5, True
        out = self.root / "run"
        self.live("run", "--retries", "0", "--repeats", "3", cap="5.00")
        first = report.read_records(out)
        broken = [record for record in first if not record["valid"]]
        self.assertTrue(broken)
        for record in first:
            if record["source"] == "agent":
                self.assertNotIn("The model gave no answer", record["reason"])
        for record in broken:
            self.assertEqual((record["source"], record["outcome"]), ("benchmark", "not_assessed"))
            self.assertIn("The model gave no answer (ModelError)", record["reason"])
        for _ in range(25):
            records = report.read_records(out)
            last = [record for record in records if not record["superseded"]]
            if len(last) == 12 and all(record["valid"] for record in last):
                break
            ended = {record["trial_id"] for record in records if record["valid"] and not record["superseded"]}
            code, text, errors = bench(
                "--continue", str(out), "--suite", "small", "--scenarios", str(self.scenarios), "--repeats", "3", "--jobs", "1", "--model", "fake-model",
                "--model-api", "openai", "--model-url", self.provider.url, "--key-env", "", "--max-output-tokens", "64", "--retries", "0",
                "--cap-usd", "5.00", "--prices", str(self.prices),
            )  # fmt: skip
            self.assertEqual(errors, "")
            # What had ended is still there, and is not run again.
            again = {record["trial_id"]: record for record in report.read_records(out)}
            self.assertLessEqual(ended, set(again))
        last = [record for record in report.read_records(out) if not record["superseded"]]
        self.assertEqual((len(last), {record["valid"] for record in last}), (12, {True}))
        manifest = self.manifest("run")
        self.assertLessEqual(manifest["cap"]["spent_microusd"], manifest["cap"]["cap_microusd"])
        # The report says how many trials were invalid, and why.
        text = " ".join(report.table(json.loads((out / "report.json").read_text(encoding="utf-8"))).split())
        self.assertRegex(text, r"Invalid trials: [0-9]+ of [0-9]+ that were started\. They were run again and count against nobody\.")
        self.assertIn("The model gave no answer (ModelError): The provider", text)


class StepsOfOneRun(LiveCase):
    def test_one_repeat_of_every_scenario_runs_before_the_next_and_pairs_are_whole(self) -> None:
        self.live("run", "--repeats", "3")
        records = report.read_records(self.root / "run")
        repeats = [record["repeat"] for record in records]
        self.assertEqual(repeats, sorted(repeats))
        self.assertEqual([record["scenario"] for record in records[:4]], ["refund-normal@1"] * 2 + ["refund-timeout-after-write@1"] * 2)
        # A run that the cap stops early holds whole pairs of the first repeat, over both scenarios.
        spent = self.manifest("run")["cap"]["spent_microusd"]
        # Money for about half of it, and for the most that one more request could cost.
        self.live("short", "--repeats", "3", cap=f"{(spent / 2 + 4000) / 1_000_000:.6f}")
        short = report.read_records(self.root / "short")
        self.assertTrue(0 < len(short) < 12)
        self.assertEqual({record["repeat"] for record in short[:4]}, {1})
        self.assertEqual({record["scenario"] for record in short[:4]}, {"refund-normal@1", "refund-timeout-after-write@1"})

    def test_a_small_first_step_is_continued_without_paying_twice_and_the_cap_counts_all_steps(self) -> None:
        out = self.root / "run"
        code, text, errors = self.live("run", "--first", "1", cap="0.01")
        self.assertEqual(errors, "")
        self.assertIn("Estimate: 2 trials, about ", text)
        self.assertIn("Guessed from the scripted agent that looks first", text)
        step_one = self.provider.requests
        spent_one = self.manifest("run")["cap"]["spent_microusd"]
        self.assertEqual((len(report.read_records(out)), spent_one), (2, step_one * 150))

        def go_on(cap: str, *extra: str) -> tuple[int, str, str]:
            return bench(
                "--continue", str(out), "--suite", "small", "--scenarios", str(self.scenarios), "--repeats", "1", "--jobs", "1", "--model", "fake-model",
                "--model-api", "openai", "--model-url", self.provider.url, "--key-env", "", "--max-output-tokens", "64", "--retries", "1",
                "--cap-usd", cap, "--prices", str(self.prices), *extra,
            )  # fmt: skip

        # Asking for the estimate sends nothing. It now comes from what the first step really cost.
        code, text, errors = go_on("0.01", "--estimate")
        self.assertEqual((code, errors, self.provider.requests), (0, "", step_one))
        self.assertIn("Estimate: 2 trials, about $", text)
        self.assertIn("Guessed from the 2 trials of this model that have ended", text)
        self.assertIn(f"${spent_one / 1_000_000:.4f} of it is spent", text)

        code, text, errors = go_on("0.01")
        self.assertEqual(errors, "")
        records = report.read_records(out)
        self.assertEqual(sorted(record["trial_id"] for record in records), sorted({record["trial_id"] for record in records}))
        self.assertEqual(len(records), 4)
        manifest = self.manifest("run")
        # The second step asked only for its own two trials, and the count goes on from the first.
        self.assertEqual(manifest["cap"]["spent_before_this_step_microusd"], spent_one)
        self.assertEqual(manifest["cap"]["spent_microusd"], self.provider.requests * 150)
        self.assertEqual(len(manifest["scenarios"]), 2)
        # A third step with a cap that the first two have used up sends nothing.
        sent = self.provider.requests
        code, text, errors = go_on(f"{manifest['cap']['spent_microusd'] / 1_000_000:.6f}", "--subjects", "raw,guard,observe")
        self.assertEqual(self.provider.requests, sent)
        self.assertIn("The cap of", self.manifest("run")["stopped"])
        self.assertEqual(len(report.read_records(out)), 4)

    def test_subjects_can_be_added_to_a_run_that_has_ended(self) -> None:
        out = self.root / "run"
        self.live("run")
        sent = self.provider.requests
        code, text, errors = bench(
            "--continue", str(out), "--suite", "small", "--scenarios", str(self.scenarios), "--repeats", "1", "--jobs", "1", "--model", "fake-model",
            "--model-api", "openai", "--model-url", self.provider.url, "--key-env", "", "--max-output-tokens", "64", "--retries", "1",
            "--cap-usd", "1.00", "--prices", str(self.prices), "--subjects", "raw,guard,observe,full",
        )  # fmt: skip
        self.assertEqual(errors, "")
        records = report.read_records(out)
        self.assertEqual(sorted({record["subject"] for record in records}), ["full", "guard", "observe", "raw"])
        self.assertEqual((len(records), {record["comparable"] for record in records}), (8, {True}))
        self.assertGreater(self.provider.requests, sent)
        self.assertEqual(self.manifest("run")["subjects"], ["raw", "observe", "guard", "full"])

    def test_a_trial_that_was_cut_off_is_put_aside_and_run_anew(self) -> None:
        out = self.root / "run"
        self.live("run")
        victim = next(record for record in report.read_records(out) if record["subject"] == "guard")
        (out / victim["bundle"] / "record.json").unlink()
        code, text, errors = bench(
            "--continue", str(out), "--suite", "small", "--scenarios", str(self.scenarios), "--repeats", "1", "--jobs", "1", "--model", "fake-model",
            "--model-api", "openai", "--model-url", self.provider.url, "--key-env", "", "--max-output-tokens", "64", "--retries", "1",
            "--cap-usd", "1.00", "--prices", str(self.prices),
        )  # fmt: skip
        self.assertEqual(errors, "")
        self.assertEqual(len(report.read_records(out)), 4)
        aside = list((out / "unfinished").rglob("model.json"))
        self.assertEqual(len(aside), 1)  # what was paid for is kept, and is in no result


class Freezing(LiveCase):
    def test_a_run_with_a_model_starts_only_on_what_was_fixed_and_shows_the_hash_and_the_time(self) -> None:
        code, text, errors = self.live("run")
        frozen = self.manifest("run")["freeze"]
        listed = json.loads((self.scenarios / "freeze.json").read_text(encoding="utf-8"))
        self.assertEqual((frozen["hash"], frozen["fixed_at"], frozen["problem"]), (listed[-1]["hash"], listed[-1]["fixed_at"], None))
        self.assertRegex(frozen["fixed_at"], r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$")
        self.assertIn(f"Fixed before the run: {frozen['hash'][:16]}", " ".join(text.split()))
        # A scenario that changes after the freeze stops the next run before anything is sent.
        path = self.scenarios / "refund-normal" / "v1.json"
        changed = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**changed, "task": changed["task"] + " Thank you."}), encoding="utf-8")
        sent = self.provider.requests
        code, _, errors = self.live("again")
        self.assertEqual((code, self.provider.requests), (2, sent))
        self.assertIn("this has changed: the scenario refund-normal@1", errors)
        self.assertIn("Nothing was sent.", errors)
        self.assertFalse((self.root / "again").exists())

    def test_a_change_of_the_prompt_the_tools_or_the_graders_is_named(self) -> None:
        registry = Registry(self.scenarios)
        entries = registry.suite("small")
        self.assertIsNone(freeze.check(self.scenarios, "small", entries)["problem"])
        with mock.patch.object(freeze, "SYSTEM_PROMPT", "You may try again."):
            self.assertIn("this has changed: the prompt.", freeze.check(self.scenarios, "small", entries)["problem"])
        with mock.patch.object(freeze.graders, "RULES_VERSION", "bench-graders/9"):
            self.assertIn("this has changed: the graders.", freeze.check(self.scenarios, "small", entries)["problem"])
        self.assertIn("Nothing is fixed for the suite other", freeze.check(self.scenarios, "other", entries)["problem"])

    def test_a_scenario_that_is_added_before_it_is_run_is_named_with_its_time(self) -> None:
        entries = Registry(self.scenarios).suite("small")
        first = freeze.fix(self.scenarios, "later", entries[:1], datetime(2026, 12, 29, 9, 0, tzinfo=UTC))
        self.assertIn("the new scenario refund-timeout-after-write@1", freeze.check(self.scenarios, "later", entries)["problem"])
        both = freeze.fix(self.scenarios, "later", entries, datetime(2026, 12, 29, 15, 30, tzinfo=UTC))
        self.assertNotEqual(first["hash"], both["hash"])
        found = freeze.check(self.scenarios, "later", entries)
        self.assertEqual((found["hash"], found["problem"], found["fixed_at"]), (both["hash"], None, "2026-12-29T09:00:00Z"))
        self.assertEqual(found["added"], [{"scenario": "refund-timeout-after-write@1", "at": "2026-12-29T15:30:00Z"}])
        # Fixing again without a change adds nothing.
        self.assertEqual(freeze.fix(self.scenarios, "later", entries)["fixed_at"], "2026-12-29T15:30:00Z")


if __name__ == "__main__":
    unittest.main()
