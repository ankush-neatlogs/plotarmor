"""The client of the decision model: what it sends, what it accepts, what it may cost."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from typing import Any
from unittest.mock import patch

from plotarmor.contract import ContractError
from plotarmor.decision import (
    DecisionFailed,
    DecisionQuestion,
    DecisionRequest,
    DecisionResponse,
    GeminiDecision,
)


class DecisionClientTest(unittest.TestCase):
    def test_decision_client_rejects_redirect_urls_and_key_leaks(self) -> None:
        with self.assertRaises(ValueError):
            GeminiDecision(url="https://evil.example/decisions")
        request = DecisionRequest("gemini-decision-2", "data", (DecisionQuestion("q", "noul", "Q"),))

        class Response:
            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def read(self, size: int) -> bytes:
                return b"secret-key"

        class Opener:
            def open(self, request: Any, timeout: float) -> Response:
                return Response()

        with patch.dict("os.environ", {"GEMINI_API_KEY": "secret-key"}), patch("urllib.request.build_opener", return_value=Opener()):
            with self.assertRaisesRegex(DecisionFailed, "key"):
                GeminiDecision().decide(request)

    def test_decision_budget_covers_all_calls(self) -> None:
        client = GeminiDecision(max_microusd=20)
        requests = [DecisionRequest("gemini-decision-2", "x" * 10, (DecisionQuestion("q", "noul", "Q"),)) for _ in range(2)]
        responses = []
        for request in requests:
            responses.append(json.dumps({"input_sha256": request.digest(), "answers": {"q": {"type": "noul", "noul": 0.01, "confidence": 0.99}}}).encode())

        class Response:
            def __init__(self, value: bytes) -> None:
                self.value = value

            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def read(self, size: int) -> bytes:
                return self.value

        class Opener:
            def __init__(self) -> None:
                self.calls = 0

            def open(self, request: Any, timeout: float) -> Response:
                value = responses[self.calls]
                self.calls += 1
                return Response(value)

        opener = Opener()
        with patch.dict("os.environ", {"GEMINI_API_KEY": "key"}), patch("urllib.request.build_opener", return_value=opener) as opened:
            client.decide(requests[0])
            with self.assertRaisesRegex(Exception, "budget"):
                client.decide(requests[1])
        self.assertEqual(opened.call_count, 1)

    def test_missing_or_invalid_answers_are_rejected(self) -> None:
        request = DecisionRequest("gemini-decision-2", "data", (DecisionQuestion("q", "noul", "Question"),))
        for data in (
            {"answers": {}},
            {"answers": {"other": {"type": "noul", "noul": 0.5}}},
            {"answers": {"q": {"type": "noul", "noul": 1.1}}},
        ):
            with self.subTest(data=data), self.assertRaises((ContractError, ValueError)):
                DecisionResponse.from_dict(data, request)

    def test_the_real_form_of_an_answer(self) -> None:
        """As Google sends it: a choice has `confidence` too, and the tokens are called total_input_tokens."""
        choices = {"none": "The user did not ask for it", "once": "Once"}
        question = DecisionQuestion("count_1", "choice", "How many?", tuple(choices), choices)
        request = DecisionRequest("gemini-decision-2", "data", (question,))
        data = {
            "answers": {"count_1": {"type": "choice", "choice": "once", "confidence": 0.995, "probabilities": {"none": 0.005, "once": 0.995}}},
            "usage": {"total_input_tokens": 10_000},
        }

        class Service:
            def open(self, sent: Any, timeout: float) -> Any:
                self.sent = json.loads(sent.data)
                return contextlib.nullcontext(io.BytesIO(json.dumps(data).encode()))

        service, client = Service(), GeminiDecision(max_microusd=2_000)
        with patch.dict("os.environ", {"GEMINI_API_KEY": "key"}), patch("urllib.request.build_opener", return_value=service):
            answer = client.decide(request)
        self.assertEqual(answer.answer("count_1").probability, 0.995)
        self.assertEqual(set(service.sent), {"model", "input", "questions"})  # it refuses a field that it does not know
        self.assertEqual(set(service.sent["questions"]["count_1"]), {"type", "instructions", "criteria"})
        self.assertEqual((client.spent_microusd, answer.usage["cost_microusd"]), (1_000, 1_000))


if __name__ == "__main__":
    unittest.main()
