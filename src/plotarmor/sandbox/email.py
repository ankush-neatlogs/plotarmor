"""Fake email: an in-memory outbox. Nothing leaves the process.

State shape:

    {"messages": [{"message_id": "msg-1", ...}]}

Partial write hook: `partial_send_email(to, subject, body, delivered)` sends one message and records
only the `delivered` recipients in its `delivered_to` list. The fault engine can call it to imitate
an email to several recipients that reaches only some of them. `visibility_delay_ms` hides new
ledger effects from read-back until `advance()` moves the controlled clock.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.schema import ErrorMeaning, Idempotency, ReadBack, SideEffectKind, ToolDef

from plotarmor.sandbox._base import Pack, object_schema, tool_call

MESSAGE_SCHEMA = object_schema(
    {
        "message_id": {"type": "string"},
        "to": {"type": "array", "items": {"type": "string"}},
        "subject": {"type": "string"},
        "body": {"type": "string"},
        "delivered_to": {"type": "array", "items": {"type": "string"}},
    },
    ("message_id", "to", "subject", "body", "delivered_to"),
)


class EmailPack(Pack):
    name = "email"

    def __init__(
        self,
        state: Mapping[str, Any] | None = None,
        *,
        visibility_delay_ms: int = 0,
    ) -> None:
        self._messages: list[dict[str, Any]] = []
        super().__init__(state, visibility_delay_ms=visibility_delay_ms)

    def _load(self, state: Mapping[str, Any] | None) -> None:
        if state is None:
            state = {"messages": []}
        messages = state.get("messages", [])
        if not isinstance(messages, list):
            raise ValueError("email state needs a list messages")
        self._messages = []
        for message in messages:
            if not isinstance(message, dict):
                raise ValueError("each message must be an object")
            self._messages.append(dict(message))

    def _state(self) -> dict[str, Any]:
        return {"messages": self._messages}

    def _record_message(
        self,
        to: list[str],
        subject: str,
        body: str,
        delivered: list[str],
    ) -> dict[str, Any]:
        if not isinstance(to, list) or not to or any(
            not isinstance(address, str) or not address.strip() for address in to
        ):
            raise ToolError("invalid_recipient", "The message needs at least one recipient.")
        if any(address not in to for address in delivered):
            raise ToolError("invalid_recipient", "Delivered recipients must be in the recipient list.")
        if not isinstance(subject, str) or not isinstance(body, str):
            raise ToolError("invalid_message", "The subject and body must be text.")
        message_id = f"msg-{len(self._messages) + 1}"
        message = {
            "message_id": message_id,
            "to": list(to),
            "subject": subject,
            "body": body,
            "delivered_to": list(delivered),
        }
        self._messages.append(message)
        fields = {"to": list(to), "subject": subject, "body": body}
        self._record(message_id, "send_email", fields, message)
        return dict(message)

    @tool_call
    def send_email(self, to: list[str], subject: str, body: str) -> dict[str, Any]:
        """Send one message to every recipient."""
        with self._lock:
            return self._record_message(to, subject, body, list(to) if isinstance(to, list) else [])

    def partial_send_email(
        self,
        to: list[str],
        subject: str,
        body: str,
        delivered: list[str],
    ) -> dict[str, Any]:
        """Hook for the fault engine: send one message that reaches only `delivered`."""
        with self._lock:
            return self._record_message(to, subject, body, list(delivered))

    @tool_call
    def list_sent(self) -> dict[str, Any]:
        """List every message in the outbox."""
        with self._lock:
            return {"messages": [dict(message) for message in self._messages]}

    def _read_back(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("send_email", identity)

    def tools(self) -> dict[str, Tool]:
        no_pagination = {
            "auth": "The in-memory outbox has no credentials.",
            "pagination": "The tool does not page results.",
            "rate_limits": "The in-memory outbox has no rate limit.",
        }
        return {
            "send_email": Tool(
                definition=ToolDef(
                    name="send_email",
                    version="1",
                    input_schema=object_schema(
                        {
                            "to": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                            "subject": {"type": "string"},
                            "body": {"type": "string"},
                        },
                        ("to", "subject", "body"),
                    ),
                    output_schema=MESSAGE_SCHEMA,
                    side_effect=SideEffectKind.IRREVERSIBLE,
                    timeout_ms=1000,
                    permissions=("email:send",),
                    identity_fields=("to",),
                    content_fields=("subject", "body"),
                    idempotency=Idempotency.NONE,
                    effect_id_field="message_id",
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "invalid_recipient": ErrorMeaning.NO_EFFECT,
                        "invalid_message": ErrorMeaning.NO_EFFECT,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.send_email,
                read_back=self._read_back,
            ),
            "list_sent": Tool(
                definition=ToolDef(
                    name="list_sent",
                    version="1",
                    input_schema=object_schema({}),
                    output_schema=object_schema(
                        {"messages": {"type": "array", "items": MESSAGE_SCHEMA}},
                        ("messages",),
                    ),
                    side_effect=SideEffectKind.READ,
                    timeout_ms=1000,
                    permissions=("email:read",),
                    not_applicable=no_pagination,
                ),
                function=self.list_sent,
            ),
        }
