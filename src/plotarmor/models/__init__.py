"""One interface to language models: live over HTTP, recorded, replayed or scripted.

    model = HttpModel(ModelSettings(api="anthropic", model="..."))   # needs a key and costs money
    model = RecordingClient(model, "run.json")                       # the same, and keeps a recording
    model = ReplayClient("run.json")                                 # no network, no key, no cost
    model = ScriptedClient([ModelResponse("Done.")])                 # a test gives the responses

All of them are a `ModelClient`. `client.py` describes the messages.
"""

from .client import ModelClient, ModelError, ModelResponse, ScriptedClient, TokenUsage, ToolCall
from .http import HttpModel, ModelSettings
from .recording import RecordingClient, RecordingMismatch, ReplayClient

__all__ = [
    "HttpModel",
    "ModelClient",
    "ModelError",
    "ModelResponse",
    "ModelSettings",
    "RecordingClient",
    "RecordingMismatch",
    "ReplayClient",
    "ScriptedClient",
    "TokenUsage",
    "ToolCall",
]
