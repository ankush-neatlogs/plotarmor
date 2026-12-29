"""Fake email: an in-memory outbox. Nothing leaves the process.

State shape:

    {"messages": [{"message_id": "msg-1", ...}]}

Partial write hook: `partial_send_email(to, subject, body, delivered)` sends one message and records
only the `delivered` recipients in its `delivered_to` list. The fault engine can call it to imitate
an email to several recipients that reaches only some of them. `visibility_delay_ms` hides new
ledger effects from read-back until `advance()` moves the controlled clock.
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from typing import Any

from plotarmor.interfaces import FoundEffect, Tool, ToolError
from plotarmor.sandbox._base import Pack, object_schema, stable_json, tool_call
from plotarmor.schema import ErrorMeaning, Idempotency, ReadBack, SideEffectKind, ToolDef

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
            message_id = str(message.get("message_id", message.get("id")))
            self._messages.append(
                {
                    "message_id": message_id,
                    "to": stable_json(message.get("to", [])),
                    "subject": message["subject"],
                    "body": message["body"],
                    "delivered_to": stable_json(message.get("delivered_to", message.get("to", []))),
                }
            )

    def _state(self) -> dict[str, Any]:
        return {"messages": self._messages}

    def state(self) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            messages = []
            for message in self._messages:
                record = dict(message)
                record["id"] = record.pop("message_id")
                messages.append(record)
            return stable_json({"messages": messages})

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
            "to": stable_json(to),
            "subject": subject,
            "body": body,
            "delivered_to": stable_json(delivered),
        }
        self._messages.append(message)
        fields = {"to": stable_json(to), "subject": subject, "body": body}
        self._record(message_id, "send_email", fields, message)
        return stable_json(message)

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
            return {"messages": stable_json(self._messages)}

    def _write_part_send_email(self, arguments: Mapping[str, Any], rng: random.Random) -> Any:
        def action() -> Any:
            to = arguments.get("to", [])
            if not isinstance(to, list) or not to:
                raise ToolError("invalid_recipient", "The message needs at least one recipient.")
            if len(to) == 1:
                delivered = list(to)
            else:
                delivered = rng.sample(list(to), k=max(1, len(to) // 2))
            self.partial_send_email(
                list(to),
                arguments.get("subject", ""),
                arguments.get("body", ""),
                delivered,
            )
            raise ToolError("partial_write", "The email reached only some recipients.")

        return self._run_tool("send_email", stable_json(dict(arguments)), action)

    def _read_back(self, identity: Mapping[str, Any]) -> tuple[FoundEffect, ...]:
        return self._effects("send_email", identity)

    def tools(self) -> dict[str, Tool]:
        no_pagination = {
            "auth": "The in-memory outbox has no credentials.",
            "pagination": "The tool does not page results.",
            "rate_limits": "The in-memory outbox has no rate limit.",
        }
        tools = {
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
                    # A second email about something else is not a repeat; the same one, reworded, is.
                    identity_fields=("to", "subject"),
                    content_fields=("body",),
                    idempotency=Idempotency.NONE,
                    effect_id_field="message_id",
                    read_back=ReadBack(settle_ms=self._visibility_delay_ms),
                    errors={
                        "invalid_recipient": ErrorMeaning.NO_EFFECT,
                        "invalid_message": ErrorMeaning.NO_EFFECT,
                        "partial_write": ErrorMeaning.UNKNOWN,
                    },
                    not_applicable=no_pagination,
                ),
                function=self.send_email,
                read_back=self._read_back,
                write_part=self._write_part_send_email,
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
        queues = self._simulation.get("queues", {})
        if isinstance(queues, Mapping):
            for target, setting in queues.items():
                if not isinstance(setting, Mapping) or not isinstance(setting.get("status_tool"), str):
                    continue
                status_name = setting["status_tool"]
                job_id = str(setting.get("job_id", "job-1"))
                status = str(setting.get("status", "queued"))

                def status_tool(
                    *,
                    job_id: str | None = None,
                    _job_id: str = job_id,
                    _status: str = status,
                    _name: str = status_name,
                ) -> dict[str, str]:
                    arguments = {"job_id": job_id} if job_id is not None else {}
                    return self._run_tool(
                        _name,
                        arguments,
                        lambda: {"job_id": job_id or _job_id, "status": _status},
                    )

                tools[status_name] = Tool(
                    definition=ToolDef(
                        name=status_name,
                        version="1",
                        input_schema=object_schema({"job_id": {"type": "string"}}),
                        output_schema=object_schema(
                            {"job_id": {"type": "string"}, "status": {"type": "string"}},
                            ("job_id", "status"),
                        ),
                        side_effect=SideEffectKind.READ,
                        timeout_ms=1000,
                        permissions=("email:read",),
                        not_applicable=no_pagination,
                    ),
                    function=status_tool,
                )
        return tools
