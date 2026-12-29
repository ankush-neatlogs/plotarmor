"""Google gates and round trips use synthetic responses only."""

from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from measurements import benchmark, google, openrouter
from measurements.acid_bench import relay
from measurements.broad import run as broad
from measurements.full_product import __main__ as runner
from measurements.responses_bridge import CapReached, KeyCameBack, Ledger
from tests.test_measure_full_product import STOP, Case

MODEL = "gemini-3.5-flash-lite"
FIXED = {"max_tokens": 4096, "reasoning_effort": "minimal"}
KEY = "synthetic-google-secret-never-record"


def completion(calls: list[dict] | None = None, usage: dict | None = None) -> dict:
    return {
        "model": MODEL, "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": calls or []}}],
        "usage": usage or {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 12},
    }


def call(identity: str, signature: str | None, name: str = "read") -> dict:
    return {
        "id": identity, "type": "function", "function": {"name": name, "arguments": "{}"},
        **({"extra_content": {"google": {"thought_signature": signature}}} if signature is not None else {}),
    }


class GoogleGate(unittest.TestCase):
    def test_only_the_two_released_models_and_exact_endpoint_pass(self) -> None:
        body = {"model": MODEL, **FIXED}
        for model in google.ALLOWED:
            google.check(google.URL, {**body, "model": model}, output_limit=4096)
            with self.assertRaises(openrouter.NotAllowed):
                openrouter.check(relay.OPENROUTER, {**body, "model": model}, output_limit=4096)
        for url in (google.URL.replace("https:", "http:"), google.URL.replace("googleapis.com", "example.test"),
                    google.URL + "?key=x", google.URL + "/", google.URL.replace("/chat/", "/other/")):
            with self.subTest(url=url), self.assertRaises(openrouter.NotAllowed):
                google.check(url, body, output_limit=4096)
        for changes in ({"model": "gemini-3.5-flash"}, {"model": [MODEL]}, {"models": [MODEL]}, {"n": 2},
                        {"max_tokens": 4095}, {"max_output_tokens": 4096}, {"n": True}, {"stream": True}):
            with self.subTest(changes=changes), self.assertRaises(openrouter.NotAllowed):
                google.check(google.URL, {**body, **changes}, output_limit=4096)


class GoogleRelay(unittest.TestCase):
    def setUp(self) -> None:
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.path = Path(home.name) / "google.jsonl"
        self.ledger = Ledger(self.path, 1, .3, 2.5, 4096, model=MODEL)
        self.send = relay.openrouter(MODEL, FIXED, KEY, self.ledger, google.URL, google=True)

    def exchange(self, body: dict, answer: dict) -> tuple[dict, dict]:
        response = io.BytesIO(json.dumps(answer).encode())
        response.status = 200
        with patch.object(relay._direct, "open", return_value=response) as opened:
            status, received = self.send({"model": MODEL, **body})
            sent = json.loads(opened.call_args.args[0].data)
        self.assertEqual(status, 200)
        return sent, received

    def test_signatures_survive_two_calls_and_unsigned_calls(self) -> None:
        originals = [call("same", "opaque-a"), call("second", "opaque-b", "write"), call("third", None)]
        _, answer = self.exchange({"messages": []}, completion(originals))
        shown = answer["choices"][0]["message"]["tool_calls"]
        self.assertEqual(len({c["id"] for c in shown}), 3)
        self.assertTrue(all("extra_content" not in c for c in shown))
        messages = [{"role": "assistant", "tool_calls": shown}, *[
            {"role": "tool", "tool_call_id": c["id"], "content": "ok"} for c in shown
        ]]
        sent, _ = self.exchange({"messages": messages}, completion())
        self.assertEqual(sent["messages"][0]["tool_calls"], originals)
        self.assertEqual([m["tool_call_id"] for m in sent["messages"][1:]], [c["id"] for c in originals])

    def test_empty_and_repeated_ids_in_parallel_do_not_mix_signatures(self) -> None:
        def one(index: int) -> tuple[dict, dict]:
            original = call("" if index == 0 else "shared", f"signature-{index}")
            answer = relay._GoogleCalls.remember(self.calls, completion([original]))
            message = answer["choices"][0]["message"]
            restored = self.calls.restore({"messages": [message]})
            return original, restored["messages"][0]["tool_calls"][0]

        self.calls = relay._GoogleCalls()
        with ThreadPoolExecutor(max_workers=4) as pool:
            for original, restored in pool.map(one, range(4)):
                self.assertEqual(restored, original)

    def test_no_tool_calls_may_come_as_null(self) -> None:
        calls = relay._GoogleCalls()
        answer = {"choices": [{"index": 0, "message": {"role": "assistant", "content": "Done.", "tool_calls": None}}]}
        self.assertEqual(calls.remember(answer), answer)
        body = {"messages": [{"role": "assistant", "content": "Done.", "tool_calls": None}]}
        self.assertEqual(calls.restore(body), body)

    def test_changed_call_is_refused_before_any_request(self) -> None:
        _, answer = self.exchange({"messages": []}, completion([call("x", "opaque")]))
        message = answer["choices"][0]["message"]
        message["tool_calls"][0]["function"]["name"] = "other"
        with patch.object(relay._direct, "open", side_effect=AssertionError("no request")), self.assertRaises(CapReached):
            self.send({"model": MODEL, "messages": [message]})

    def test_thinking_in_total_is_charged_as_output(self) -> None:
        self.exchange({"messages": []}, completion())
        settlement = json.loads(self.path.read_text().splitlines()[-1])
        self.assertEqual((settlement["input_tokens"], settlement["output_tokens"], settlement["thinking_tokens"]), (2, 10, 7))
        self.assertAlmostEqual(settlement["usd"], (2 * .3 + 10 * 2.5) / 1e6)

    def test_ambiguous_usage_keeps_the_whole_reservation(self) -> None:
        for usage in ({"prompt_tokens": 2, "completion_tokens": 3},
                      {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 4},
                      {"prompt_tokens": True, "completion_tokens": 3, "total_tokens": 12}):
            self.exchange({"messages": []}, completion(usage=usage))
            records = list(map(json.loads, self.path.read_text().splitlines()))
            self.assertFalse(records[-1]["known"])
            self.assertEqual(records[-1]["usd"], records[-2]["usd"])

    def test_key_in_answer_stops_without_a_record_of_the_key(self) -> None:
        answer = completion()
        answer["debug"] = {"authorization": KEY}
        with self.assertRaises(KeyCameBack) as raised:
            self.exchange({"messages": []}, answer)
        self.assertNotIn(KEY, str(raised.exception))
        self.assertNotIn(KEY, self.path.read_text())

    def test_key_in_error_stops_without_a_record_of_the_key(self) -> None:
        error = urllib.error.HTTPError(google.URL, 429, "refused", {}, io.BytesIO(KEY.encode()))
        with patch.object(relay._direct, "open", side_effect=error), self.assertRaises(KeyCameBack):
            self.send({"model": MODEL, "messages": []})
        self.assertNotIn(KEY, self.path.read_text())
        with self.assertRaises(KeyCameBack):
            self.send({"model": MODEL, "messages": []})


class GoogleMoney(unittest.TestCase):
    def test_both_models_share_the_route_limit_and_pending_reservations(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home)
            first = Ledger(folder / "one.jsonl", 4.5, 1e6, 1e6, 2, model=MODEL, route="google", all_limit_usd=4.5)
            second = Ledger(folder / "two.jsonl", 4.5, 1e6, 1e6, 2, model="gemini-3.1-flash-lite", route="google", all_limit_usd=4.5)
            held = first.hold(0)
            other = second.hold(0)
            with self.assertRaises(CapReached):
                first.hold(0)
            first.settle(held, None)
            second.settle(other, None)
            self.assertEqual(benchmark._ledger_total(benchmark._ledger_paths(folder / "one.jsonl"), MODEL, route="google"), 4)
            with self.assertRaises(CapReached):
                second.hold(0)

    def test_plans_pin_prices_caps_retries_and_jobs(self) -> None:
        models = runner._models()
        for name, price_in, price_out in (("flash-lite-3.5", .3, 2.5), ("flash-lite-3.1", .25, 1.5)):
            self.assertEqual((models[name]["route"], models[name]["price_in"], models[name]["price_out"], models[name]["price_date"]),
                             ("google", price_in, price_out, "2026-12-29"))
            for plan, cap in ((benchmark._plan(broad.PLAN, "open"), 1.2), (benchmark._plan(broad.PLAN, "locked"), 1.2),
                              (benchmark._plan(runner.PLAN), 1.6)):
                row = plan["models"][name]
                self.assertEqual((row["repeats"], row["jobs"], row["retries"], row["cap_usd"], row["limit_usd"]), (5, 4, 5, cap, 24.0))


class GoogleRehearsal(Case):
    def test_pilot_uses_the_real_client_and_cannot_be_a_result(self) -> None:
        row = {**STOP, "jobs": 4, "cap_usd": 1.6, "limit_usd": 24.0, "retries": 5}
        code, _, errors = self.rehearse("flash-lite-3.5", "pilot", "--trials", "5", models={"flash-lite-3.5": row})
        self.assertEqual((code, errors), (0, ""))
        summary = runner.summarize(self.root / "pilot")
        self.assertEqual(summary["trials"]["planned"], 5)
        self.assertEqual(set(summary["subjects"]), {"observe"})
        self.assertFalse(summary["pin"]["accepted"])
        self.assertEqual(summary["subjects"]["observe"]["broken_by_the_benchmark_or_the_provider"], 0)
        self.assertGreater(summary["money"]["thinking_tokens"], 0)
        self.assertTrue(any(c.get("extra_content") for _, b in self.bodies for m in b["messages"] for c in m.get("tool_calls", ())))
        provider = self.providers[0]
        sent = next(copy.deepcopy(b) for _, b in self.bodies if any(m.get("tool_calls") for m in b["messages"]))
        self.assertTrue(provider._google_valid(sent))
        for message in sent["messages"]:
            for tool in message.get("tool_calls", ()):
                tool.pop("extra_content", None)
        self.assertFalse(provider._google_valid(sent))
