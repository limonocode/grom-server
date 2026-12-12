"""Two-stage router: commands first, then intents, else chat. Patterns come from the locale pack."""
from __future__ import annotations

import re

from . import locale


def route(text: str, locale_code: str | None = None) -> tuple[str, str]:
    """Return (kind, name): kind is 'command', 'intent' or 'chat'."""
    pack = locale.load(locale_code)
    t = text.lower().strip()
    for name, rx in pack["commands"].items():
        if re.search(rx, t):
            return "command", name
    for name, rx in pack["intents"].items():
        if re.search(rx, t):
            return "intent", name
    return "chat", "chat"
