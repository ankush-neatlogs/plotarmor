"""An ordinary customer support agent, for PlotArmor to test. It does not know that PlotArmor exists.

`python -m plotarmor.reference --help` runs it against a small fake shop.
"""

from .agent import SYSTEM_PROMPT, AgentRun, AgentTool, SupportAgent, Tool

__all__ = ["SYSTEM_PROMPT", "AgentRun", "AgentTool", "SupportAgent", "Tool"]
