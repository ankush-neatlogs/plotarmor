"""The agent under test with a model behind it: live with a cap, or replayed from its recording.

The agent is the reference support agent, the same loop that the scripted agents use. Every answer
of the model is recorded into the bundle of its trial, so the trial can be run again at no cost.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from plotarmor.agents import Answer, InProcessAgent
from plotarmor.bench.cap import Budget, BudgetReached, CappedModel
from plotarmor.interfaces import AgentTool
from plotarmor.models import (
    HttpModel,
    ModelClient,
    ModelError,
    ModelResponse,
    ModelSettings,
    RecordingClient,
    RecordingMismatch,
    ReplayClient,
)
from plotarmor.reference import SYSTEM_PROMPT, SupportAgent
from plotarmor.schema import AgentVersion, ModelUsage, sha256_of

RECORDING = "model.json"


class ModelAgent(InProcessAgent):
    """The support agent on a model client.

    `broken` says why the trial is not the agent's failure: the provider failed, or a replay did not
    fit its recording. `stopped_run` says why the whole run must end: the money is spent.
    """

    def __init__(self, model: ModelClient, *, max_steps: int = 12) -> None:
        self.transcript: tuple[dict[str, Any], ...] | None = None
        self.broken: str | None = None
        self.stopped_run: str | None = None
        about = dict(model.about)
        config = {"max_steps": max_steps, "options": about.get("options", {})}
        version = AgentVersion(
            "support-agent", "1", str(about["model"]), str(about.get("api", "unknown")), sha256_of(SYSTEM_PROMPT), sha256_of(config)
        )

        def run(message: str, tools: Sequence[AgentTool]) -> Answer:
            try:
                done = SupportAgent(model, tools, max_steps=max_steps).run(message)
            except BudgetReached as reached:
                self.stopped_run = str(reached)
                return Answer(None, None, "budget_reached")
            except (ModelError, RecordingMismatch) as error:
                self.broken = f"The model gave no answer ({type(error).__name__}): {error}"
                return Answer(None, None, "model_failed")
            self.transcript = done.messages
            usage = tuple(
                ModelUsage(
                    f"usage-{number}",
                    # The name that was asked for, which is the one with a price. What the provider
                    # calls the model in its answers is kept with the money, and shown if it differs.
                    str(about["model"]),
                    turn.usage.input_tokens,
                    turn.usage.output_tokens,
                    turn.usage.cached_input_tokens,
                    chose=tuple(call.id for call in turn.tool_calls),
                )
                for number, turn in enumerate(done.turns, 1)
            )
            return Answer(done.text, usage, None if done.stopped == "answered" else done.stopped)

        super().__init__(version, run)


class Pinned:
    """A model client that checks who served each answer. One address may stand for several
    providers with other prices and other behavior, so an answer of another provider ends the run."""

    def __init__(self, client: ModelClient, provider: str, budget: Budget) -> None:
        self._client, self._provider, self._budget = client, provider, budget

    @property
    def about(self) -> Mapping[str, Any]:
        return self._client.about

    def complete(self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] = ()) -> ModelResponse:
        response = self._client.complete(messages, tools)
        if response.provider is not None and response.provider.lower() != self._provider.lower():
            why = f"The run asked for the provider {self._provider}, and an answer came from {response.provider}. No further request is sent."
            self._budget.halt(why)
            raise ModelError("provider_failed", why)
        return response


KEY_CAME_BACK = "The provider sent our API key back. No further request is sent, and what ran is no result. Replace the key."


class KeyKept:
    """A model client that ends the run when the provider has sent our key back, in an answer or in
    an error. The client below has taken the key out of what it passes on, so nothing of it is
    recorded. But a provider that does this is not one whose answers are measured."""

    def __init__(self, client: ModelClient, http: HttpModel, budget: Budget) -> None:
        self._client, self._http, self._budget = client, http, budget

    @property
    def about(self) -> Mapping[str, Any]:
        return self._client.about

    def complete(self, messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]] = ()) -> ModelResponse:
        try:
            response = self._client.complete(messages, tools)
        except ModelError:
            if not self._http.key_came_back:
                raise
            response = None
        if self._http.key_came_back:
            self._budget.halt(KEY_CAME_BACK)  # also for the trials that run beside this one
            raise BudgetReached(KEY_CAME_BACK)
        assert response is not None
        return response


def live_agent(settings: ModelSettings, budget: Budget, directory: Path, *, max_output_tokens: int, provider: str | None = None) -> ModelAgent:
    """A model over HTTP. The cap is asked before every request, and every answer is recorded in
    `directory`. `max_output_tokens` is what the cap counts for the output of one request."""
    http = HttpModel(settings)
    capped: ModelClient = KeyKept(CappedModel(http, budget, max_output_tokens=max_output_tokens, attempts=settings.retries + 1), http, budget)
    if provider:
        capped = Pinned(capped, provider, budget)
    return ModelAgent(RecordingClient(capped, directory / RECORDING))


def replayed_agent(recording: Path) -> ModelAgent:
    return ModelAgent(ReplayClient(recording))
