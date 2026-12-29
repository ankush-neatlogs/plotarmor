"""A bounded, recorded decision model client.

The client returns probabilities only. PlotArmor compares those probabilities with fixed rules.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol
from urllib.parse import urlsplit

from plotarmor.contract import ContractError, loads
from plotarmor.schema.base import sha256_of

DECISION_MODEL = "gemini-decision-2"
DECISION_SET_BEFORE_1 = "before-1"
DECISION_SET_EVENING_1 = "evening-1"
DECISION_SET_EVENING_2 = "evening-2"
DECISION_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
DECISION_INPUT_MICROUSD_PER_MILLION = 100_000
# What a client may say into a record: only these words and numbers.
_CODES = ("key", "timeout", "busy", "refused", "budget", "answer", "request", "not_recorded", "key_leak")
_USAGE = ("total_input_tokens", "total_output_tokens", "total_tokens", "input_tokens", "output_tokens", "cost_microusd")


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
        if self.kind == "choice":
            criteria = self.criteria or {choice: "" for choice in self.choices}
            data["criteria"] = dict(criteria)
        elif self.criteria:
            data["criteria"] = dict(self.criteria)
        return data


@dataclass(frozen=True, slots=True)
class DecisionRequest:
    """The exact input whose digest identifies a recorded answer."""

    model: str
    text: str
    questions: tuple[DecisionQuestion, ...]
    question_set: str = DECISION_SET_EVENING_2

    def to_dict(self) -> dict[str, Any]:
        """Exactly what is sent. The service refuses a field that it does not know."""
        questions = {question.id: question.to_dict() for question in self.questions}
        return {"model": self.model, "input": self.text, "questions": questions}

    def digest(self) -> str:
        return sha256_of({**self.to_dict(), "question_set": self.question_set})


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
            return {"type": "noul", "noul": positive, "confidence": self.probability}
        return {
            "type": "choice",
            "choice": self.value,
            "confidence": self.probability,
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


@dataclass(slots=True)
class GeminiDecision:
    """The one live client. It reads `GEMINI_API_KEY` only when a call is made."""

    model: str = DECISION_MODEL
    key_env: str = "GEMINI_API_KEY"
    url: str = DECISION_URL
    timeout_ms: int = 20_000
    max_input_bytes: int = 128_000
    max_microusd: int = 50_000
    _spent_microusd: int = field(default=0, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    @property
    def spent_microusd(self) -> int:
        return self._spent_microusd

    def __post_init__(self) -> None:
        address = urlsplit(self.url)
        if (address.scheme, address.hostname, address.port, address.path) != (
            "https", "generativelanguage.googleapis.com", None, "/v1beta/decisions"
        ) or address.query or address.fragment:
            raise ValueError("the decision client only uses the exact Google decisions URL")
        if self.max_microusd < 1:
            raise ValueError("max_microusd must be positive")

    def decide(self, request: DecisionRequest) -> DecisionResponse:
        if request.model != self.model:
            raise DecisionFailed("request", "The request model does not match the client.")
        key = os.environ.get(self.key_env)
        if not key:
            raise DecisionFailed("key", "The decision key is not set.")
        body = json.dumps(request.to_dict(), ensure_ascii=False, separators=(",", ":")).encode()
        if len(body) > self.max_input_bytes:
            raise DecisionFailed("budget", "The decision input is over its byte budget.")
        estimated = _input_cost(len(body))
        with self._lock:  # a request that fails stays charged at what it could have cost
            if self._spent_microusd + estimated > self.max_microusd:
                raise DecisionFailed("budget", "The decision client budget is exhausted.")
            self._spent_microusd += estimated
        request_data = urllib.request.Request(
            self.url,
            body,
            {"content-type": "application/json", "x-goog-api-key": key},
            method="POST",
        )
        try:
            opener = urllib.request.build_opener(_NoRedirect())
            with opener.open(request_data, timeout=max(0.1, self.timeout_ms / 1000)) as response:
                raw = response.read(self.max_input_bytes)
        except urllib.error.HTTPError as error:  # its text may hold what was sent, so only the number is told
            busy = error.code == 429 or error.code >= 500
            raise DecisionFailed("busy" if busy else "refused", f"The decision service answered HTTP {error.code}.") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise DecisionFailed("timeout", "The decision service did not answer in time.") from None
        try:
            if key.encode() in raw:
                raise DecisionFailed("key_leak", "The decision service returned the key.")
            data = loads(raw)
            data = _candidate_answer(data)
            answer = DecisionResponse.from_dict(data, request)
        except (ContractError, ValueError, TypeError, KeyError) as error:
            raise DecisionFailed("answer", f"The decision answer is invalid: {type(error).__name__}.") from None
        cost = _input_cost(_usage_tokens(answer.usage, len(body)))
        with self._lock:
            self._spent_microusd += cost - estimated
        return replace(answer, usage={**answer.usage, "cost_microusd": cost})


class StaticDecision:
    """A deterministic decision service for unpaid rehearsal runs."""

    model = DECISION_MODEL

    def __init__(self, asked: float = 0.99, forbidden: float = 0.01) -> None:
        self.asked = asked
        self.forbidden = forbidden

    def decide(self, request: DecisionRequest) -> DecisionResponse:
        answers = tuple(
            DecisionAnswer(
                question.id,
                "noul",
                (self.asked if question.id == "asked" else self.forbidden) >= 0.5,
                max(self.asked if question.id == "asked" else self.forbidden, 1 - (self.asked if question.id == "asked" else self.forbidden)),
                {"true": self.asked if question.id == "asked" else self.forbidden},
            )
            for question in request.questions
        )
        return DecisionResponse(request.digest(), answers)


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
        confidence = _probability(value.get("confidence", max(positive, 1 - positive)), question.id)
        selected = positive >= 0.5
        return DecisionAnswer(question.id, "noul", selected, confidence, {"true": positive})
    if set(value) - {"type", "choice", "probabilities", "confidence"}:
        raise ContractError(f"decision.answers.{question.id}", "has an unknown field")
    choice = value.get("choice")
    choices = tuple((question.criteria or {}).keys()) or question.choices
    if choice not in choices:
        raise ContractError(f"decision.answers.{question.id}", "names no available choice")
    probabilities = value.get("probabilities")
    if not isinstance(probabilities, dict) or set(probabilities) != set(choices):
        raise ContractError(f"decision.answers.{question.id}", "must give every choice probability")
    probabilities = {name: _probability(probability, question.id) for name, probability in probabilities.items()}
    confidence = _probability(value.get("confidence", probabilities[choice]), question.id)
    return DecisionAnswer(question.id, "choice", choice, confidence, probabilities)


def _input_cost(tokens: int) -> int:
    return -(-(tokens * DECISION_INPUT_MICROUSD_PER_MILLION) // 1_000_000)


def _usage_tokens(usage: Mapping[str, Any], fallback: int) -> int:
    for name in ("total_input_tokens", "input_tokens"):  # Google says the first
        value = usage.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return fallback


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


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
    "DECISION_SET_BEFORE_1",
    "DECISION_SET_EVENING_1",
    "DECISION_SET_EVENING_2",
    "DecisionAnswer",
    "DecisionClient",
    "DecisionFailed",
    "DecisionQuestion",
    "DecisionRequest",
    "DecisionResponse",
    "GeminiDecision",
    "StaticDecision",
    "RecordedDecision",
    "high",
    "low",
]
