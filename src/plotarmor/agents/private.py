"""What an agent was given to log in with, and must not leave in the records of a run."""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Iterable, Mapping
from typing import Any

from plotarmor.schema import AgentResult

REDACTED = "[redacted]"
SHORTEST = 4  # characters. Anything shorter would be found by chance in what the agent says
_NAME = re.compile("auth|cookie|credential|key|pass|secret|session|sig|token", re.IGNORECASE)


class Private:
    """The one place where everything that comes from an agent passes: its tool calls and its result.

    It finds a value as it was given, anywhere in a text. An agent that writes it in another way, such as
    backwards, gets it through.
    """

    def __init__(self, values: Iterable[str]) -> None:
        found = {value for value in values if len(value) >= SHORTEST}
        self._values = sorted(found, key=len, reverse=True)  # the longest first, or a part would stay

    def clean(self, value: Any) -> Any:
        """A copy without these values, also in the names of fields."""
        if isinstance(value, str):
            for private in self._values:
                value = value.replace(private, REDACTED)
            return value
        if isinstance(value, Mapping):
            return {self.clean(name): self.clean(item) for name, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.clean(item) for item in value]
        if isinstance(value, (int, float)) and any(private in str(value) for private in self._values):
            return None  # a number that is the login, or holds it
        return value

    def result(self, result: AgentResult) -> AgentResult:
        given = result.to_dict()
        version = given.pop("agent")  # it comes from the owner, and names the agent under test
        cleaned = self.clean(given)
        return result if cleaned == given else AgentResult.from_dict({**cleaned, "agent": version})


def private_values(named: Mapping[str, str]) -> set[str]:
    """The values whose name says that they are private, whole and in their parts: without `Bearer`, and the
    name and the password in a `Basic` login."""
    found: set[str] = set()
    for name, value in named.items():
        if not _NAME.search(name):
            continue
        scheme, _, rest = value.partition(" ")
        found |= {value, rest.strip()}
        if scheme.lower() == "basic":
            try:
                login = base64.b64decode(rest, validate=True).decode()
            except (binascii.Error, ValueError):
                continue
            found |= {login, login.partition(":")[2]}
        if "cookie" in name.lower():
            found |= {pair.partition("=")[2].strip() for pair in value.split(";")}
    return found
