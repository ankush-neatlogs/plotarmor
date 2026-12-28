"""Small model-client interfaces and deterministic clients.

The clients deliberately expose provider responses in one provider-neutral shape so
the reference agent can be exercised with recorded or scripted responses.
"""

from .client import (
    AnthropicMessagesClient,
    ModelClient,
    ModelClientSettings,
    ModelClientError,
    ModelResponse,
    OpenAIChatClient,
    ScriptedClient,
    TokenUsage,
    ToolCall,
    create_client,
)
from .recording import RecordingClient, ReplayClient, RecordingMismatch

__all__ = [
    "AnthropicMessagesClient",
    "ModelClient",
    "ModelClientSettings",
    "ModelClientError",
    "ModelResponse",
    "OpenAIChatClient",
    "RecordingClient",
    "RecordingMismatch",
    "ReplayClient",
    "ScriptedClient",
    "TokenUsage",
    "ToolCall",
    "create_client",
]
