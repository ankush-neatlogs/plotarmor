"""The adapter for an agent that is a local command and reaches its tools over MCP."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Sequence
from pathlib import Path

from plotarmor.agents.command import CommandAgent, absolute, run_folder
from plotarmor.agents.stopping import Runs, ended
from plotarmor.agents.tool_server import ToolServer
from plotarmor.interfaces import AgentTool
from plotarmor.schema import AgentResult, AgentVersion

CONFIG = "{mcp_config}"


class McpAgent:
    """Run a local command as an `AgentAdapter`, and give it the tools as an MCP server.

    `{mcp_config}` in an argument becomes the path of a file with the address of that server, in the form
    that most MCP clients read: `{"mcpServers": {"tools": {"type": "http", "url", "headers"}}}`.

    The command gets the message and gives its answer as a `CommandAgent` does, in a working folder of
    its own. Only the tools go another way, so its `run` line names none.
    """

    def __init__(self, version: AgentVersion, command: Sequence[str]) -> None:
        CommandAgent(version, command)  # the same rules for the command
        if not any(CONFIG in part for part in command):
            raise ValueError(f"command needs {CONFIG} in one argument, such as --mcp-config {CONFIG}.")
        self._version, self._command = version, tuple(absolute(part) for part in command)
        self._runs = Runs()

    def version(self) -> AgentVersion:
        return self._version

    def stop(self) -> None:
        self._runs.stop()

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        ends_at = time.monotonic() + deadline_ms / 1000
        with self._runs.one() as stopped, run_folder() as folder, ToolServer(tools, ends_at) as server:
            stopped.then(server.end_calls)
            file = Path(folder, "mcp.json")
            entry = {"type": "http", "url": server.mcp_url, "headers": {"Authorization": f"Bearer {server.token}"}}
            with open(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
                json.dump({"mcpServers": {"tools": entry}}, out)
            left_ms = int((ends_at - time.monotonic()) * 1000)
            agent = CommandAgent(self._version, [part.replace(CONFIG, str(file)) for part in self._command])
            result = agent.run_in(folder, message, (), left_ms, stopped)
            return server.private.result(ended(result, server.finish(), stopped.is_set()))
