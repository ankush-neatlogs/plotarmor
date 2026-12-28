"""The agent under test with a model behind it: live with a cap, or replayed from its recording.

The agent is the reference support agent, the same loop that the scripted agents use. Every answer
of the model is recorded into the bundle of its trial, so the trial can be run again at no cost.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from plotarmor.agents import Answer, InProcessAgent
from plotarmor.bench.cap import Budget, BudgetReached, CappedModel
from plotarmor.interfaces import AgentTool
from plotarmor.models import (
    HttpModel,
    ModelClient,
    ModelError,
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
                    turn.model_id or str(about["model"]),
                    turn.usage.input_tokens,
                    turn.usage.output_tokens,
                    turn.usage.cached_input_tokens,
                    chose=tuple(call.id for call in turn.tool_calls),
                )
                for number, turn in enumerate(done.turns, 1)
            )
            return Answer(done.text, usage, None if done.stopped == "answered" else done.stopped)

        super().__init__(version, run)


def live_agent(settings: ModelSettings, budget: Budget, directory: Path, *, max_output_tokens: int) -> ModelAgent:
    """A model over HTTP. The cap is asked before every request, and every answer is recorded in
    `directory`."""
    capped = CappedModel(HttpModel(settings), budget, max_output_tokens=max_output_tokens, attempts=settings.retries + 1)
    return ModelAgent(RecordingClient(capped, directory / RECORDING))


def replayed_agent(recording: Path) -> ModelAgent:
    return ModelAgent(ReplayClient(recording))
