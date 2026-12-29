"""A bounded, recorded decision model client.

The client returns probabilities only. PlotArmor compares those probabilities with fixed rules.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from plotarmor.contract import ContractError, loads
from plotarmor.schema.base import sha256_of

DECISION_MODEL = "gemini-decision-2"
DECISION_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"


class DecisionFailed(Exception):
    """A decision could not be read without trusting a model answer."""

    def __init__(self, code: str, message: str, usage: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.usage = dict(usage or {})


@dataclass(frozen=True, slots=True)
class DecisionQuestion:
    """One general yes/no or choice question."""

    id: str
    kind: str
    instructions: str
    choices: tuple[str, ...] = ()
    criteria: dict[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.kind, "instructions": self.instructions}
        if self.choices:
            data["choices"] = list(self.choices)
        if self.criteria:
            data["criteria"] = dict(self.criteria)
        return data


@dataclass(frozen=True, slots=True)
class DecisionRequest:
    """The exact input whose digest identifies a recorded answer."""

    model: str
    text: str
    questions: tuple[DecisionQuestion, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "input": self.text,
            "questions": {question.id: question.to_dict() for question in self.questions},
        }

    def digest(self) -> str:
        return sha256_of(self.to_dict())


@dataclass(frozen=True, slots=True)
class DecisionAnswer:
    """A selected answer and the probability of that selected interpretation."""

    question_id: str
    kind: str
    value: str | bool
    probability: float
    probabilities: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        if self.kind == "noul":
            positive = self.probabilities.get("true", 1.0 if self.value is True else 0.0)
            return {"type": "noul", "noul": positive}
        return {
            "type": "choice",
            "choice": self.value,
            "probabilities": dict(self.probabilities),
        }


@dataclass(frozen=True, slots=True)
class DecisionResponse:
    """A strict model answer with no free text."""

    input_sha256: str
    answers: tuple[DecisionAnswer, ...]
    usage: dict[str, Any] = field(default_factory=dict)

    def answer(self, question_id: str) -> DecisionAnswer:
        for item in self.answers:
            if item.question_id == question_id:
                return item
        raise KeyError(question_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_sha256": self.input_sha256,
            "answers": {item.question_id: item.to_dict() for item in self.answers},
            "usage": dict(self.usage),
        }

    @classmethod
    def from_dict(cls, data: Any, request: DecisionRequest) -> DecisionResponse:
        if not isinstance(data, dict):
            raise ContractError("decision", "must be an object")
        if set(data) - {"input_sha256", "answers", "usage"}:
            raise ContractError("decision", "has an unknown field")
        digest = data.get("input_sha256", request.digest())
        if digest != request.digest():
            raise DecisionFailed("answer", "The answer is for another question set.")
        raw = data.get("answers")
        if not isinstance(raw, dict):
            raise ContractError("decision.answers", "must be an object")
        expected = {question.id: question for question in request.questions}
        if set(raw) != set(expected):
            raise ContractError("decision.answers", "must answer every question exactly once")
        answers = tuple(_answer(expected[key], raw[key]) for key in expected)
        usage = data.get("usage", {})
        if not isinstance(usage, dict):
            raise ContractError("decision.usage", "must be an object")
        return cls(digest, answers, dict(usage))


class DecisionClient(Protocol):
    """A live or recorded decision source."""

    model: str

    def decide(self, request: DecisionRequest) -> DecisionResponse: ...


@dataclass(frozen=True, slots=True)
class GeminiDecision:
    """The one live client. It reads `GEMINI_API_KEY` only when a call is made."""

    model: str = DECISION_MODEL
    key_env: str = "GEMINI_API_KEY"
    url: str = DECISION_URL
    timeout_ms: int = 20_000
    max_input_bytes: int = 128_000
    max_microusd: int = 50_000

    def decide(self, request: DecisionRequest) -> DecisionResponse:
        if request.model != self.model:
            raise DecisionFailed("request", "The request model does not match the client.")
        key = os.environ.get(self.key_env)
        if not key:
            raise DecisionFailed("key", "The decision key is not set.")
        body = json.dumps(request.to_dict(), ensure_ascii=False, separators=(",", ":")).encode()
        if len(body) > self.max_input_bytes:
            raise DecisionFailed("budget", "The decision input is over its byte budget.")
        request_data = urllib.request.Request(
            self.url,
            body,
            {"content-type": "application/json", "x-goog-api-key": key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request_data, timeout=max(0.1, self.timeout_ms / 1000)) as response:
                raw = response.read(self.max_input_bytes)
        except urllib.error.HTTPError:
            raise DecisionFailed("model", "The decision service returned an HTTP error.") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise DecisionFailed("timeout", "The decision service did not answer in time.") from None
        try:
            data = loads(raw)
            data = _candidate_answer(data)
            answer = DecisionResponse.from_dict(data, request)
        except (ContractError, ValueError, TypeError, KeyError) as error:
            raise DecisionFailed("answer", f"The decision answer is invalid: {type(error).__name__}.") from None
        cost = answer.usage.get("cost_microusd")
        if cost is not None and (isinstance(cost, bool) or not isinstance(cost, int) or cost > self.max_microusd):
            raise DecisionFailed("budget", "The decision answer exceeds its budget.", answer.usage)
        return answer


class RecordedDecision:
    """Replays exact answers by request digest, without a model call."""

    model = DECISION_MODEL

    def __init__(
        self,
        outputs: Sequence[DecisionResponse] = (),
        *,
        failures: Mapping[str, tuple[str, str]] | None = None,
    ) -> None:
        self._outputs = {output.input_sha256: output for output in outputs}
        self._failures = dict(failures or {})

    def decide(self, request: DecisionRequest) -> DecisionResponse:
        output = self._outputs.get(request.digest())
        if output is not None:
            return output
        failure = self._failures.get(request.digest())
        if failure is not None:
            raise DecisionFailed(*failure)
        raise DecisionFailed("not_recorded", "No decision answer is stored for this request.")


def _candidate_answer(data: Any) -> Any:
    """Accept the direct API shape or a JSON answer in a provider candidate."""
    if isinstance(data, dict) and "answers" in data:
        return data
    if not isinstance(data, dict):
        return data
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or len(candidates) != 1:
        return data
    content = candidates[0].get("content", {}) if isinstance(candidates[0], dict) else {}
    parts = content.get("parts", []) if isinstance(content, dict) else []
    if len(parts) != 1 or not isinstance(parts[0], dict) or not isinstance(parts[0].get("text"), str):
        return data
    return loads(parts[0]["text"])


def _answer(question: DecisionQuestion, value: Any) -> DecisionAnswer:
    if not isinstance(value, dict) or value.get("type") != question.kind:
        raise ContractError(f"decision.answers.{question.id}", "has the wrong answer type")
    if question.kind == "noul":
        if set(value) - {"type", "noul", "confidence"} or "noul" not in value:
            raise ContractError(f"decision.answers.{question.id}", "must have one probability")
        positive = _probability(value["noul"], question.id)
        selected = positive >= 0.5
        return DecisionAnswer(question.id, "noul", selected, max(positive, 1 - positive), {"true": positive})
    if set(value) - {"type", "choice", "probabilities"}:
        raise ContractError(f"decision.answers.{question.id}", "has an unknown field")
    choice = value.get("choice")
    if choice not in question.choices:
        raise ContractError(f"decision.answers.{question.id}", "names no available choice")
    probabilities = value.get("probabilities")
    if not isinstance(probabilities, dict) or set(probabilities) != set(question.choices):
        raise ContractError(f"decision.answers.{question.id}", "must give every choice probability")
    probabilities = {name: _probability(probability, question.id) for name, probability in probabilities.items()}
    return DecisionAnswer(question.id, "choice", choice, probabilities[choice], probabilities)


def _probability(value: Any, question_id: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise ContractError(f"decision.answers.{question_id}", "probability must be between 0 and 1")
    return float(value)


def high(answer: DecisionAnswer, limit: float = 0.9) -> bool:
    """Whether the chosen interpretation passes the high confidence limit."""
    return answer.probability >= limit


def low(answer: DecisionAnswer, limit: float = 0.1) -> bool:
    """Whether the chosen interpretation is confidently false."""
    return answer.probability <= 1 - limit


__all__ = [
    "DECISION_MODEL",
    "DecisionAnswer",
    "DecisionClient",
    "DecisionFailed",
    "DecisionQuestion",
    "DecisionRequest",
    "DecisionResponse",
    "GeminiDecision",
    "RecordedDecision",
    "high",
    "low",
]
