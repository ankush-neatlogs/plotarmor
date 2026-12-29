"""Agent adapters, and one run of an agent in a sandbox. The agent needs no code for PlotArmor."""

from plotarmor.agents.command import CommandAgent
from plotarmor.agents.http import HttpAgent
from plotarmor.agents.in_process import Answer, InProcessAgent
from plotarmor.agents.mcp import McpAgent
from plotarmor.agents.trial import DifferentInputs, Trial, UnfinishedCall, run_trial, same_inputs

__all__ = [
    "Answer",
    "CommandAgent",
    "DifferentInputs",
    "HttpAgent",
    "InProcessAgent",
    "McpAgent",
    "Trial",
    "UnfinishedCall",
    "run_trial",
    "same_inputs",
]
