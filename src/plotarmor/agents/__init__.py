"""Agent adapters, and one run of an agent in a sandbox. The agent needs no code for PlotArmor."""

from plotarmor.agents.in_process import Answer, InProcessAgent
from plotarmor.agents.trial import DifferentInputs, Trial, run_trial, same_inputs

__all__ = ["Answer", "DifferentInputs", "InProcessAgent", "Trial", "run_trial", "same_inputs"]
