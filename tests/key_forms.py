"""The ways in which a provider could send a key back that one step turns into the key again."""

from __future__ import annotations

import base64
from urllib.parse import quote


def forms(key: str) -> dict[str, str]:
    """As text inside a JSON string."""
    header = f"Authorization: Bearer {key}"

    def encoded(text: str) -> str:
        return base64.b64encode(text.encode()).decode()

    return {
        "as it is": key,
        "in a header": header,
        "JSON escapes": "".join(f"\\u{ord(char):04X}" for char in key),
        "percent": "".join(f"%{ord(char):02x}" for char in key),
        "percent, twice": quote(quote(header, safe=""), safe=""),
        "HTML": "".join(f"&#x{ord(char):x};" for char in key),
        "base64": encoded(key),
        "base64 of a header": encoded(header),
        "base64 of a login": encoded(f"user:{key}"),
        "base64 for addresses": base64.urlsafe_b64encode(f"~~?{key}?~".encode()).decode().rstrip("="),
        "hex": key.encode().hex().upper(),
    }
