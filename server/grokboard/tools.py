"""Legacy API for standalone clients. Realtime sessions use layers.Hooks.schemas()."""

from __future__ import annotations

import datetime as _dt
from collections.abc import Callable

DEVICE_TOOLS = (
    "self.audio_speaker.set_volume",
    "self.screen.set_brightness",
    "self.get_device_status",
)

_REGISTRY: dict[str, dict] = {}


def tool(name: str, description: str, parameters: dict):
    def deco(fn: Callable):
        _REGISTRY[name] = {
            "fn": fn,
            "schema": {
                "type": "function",
                "name": name,
                "description": description,
                "parameters": parameters,
            },
        }
        return fn

    return deco


@tool(
    "get_time",
    "Current local time",
    {"type": "object", "properties": {"tz_offset_h": {"type": "number"}}},
)
def get_time(tz_offset_h: float = 3.0) -> dict:
    now = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=tz_offset_h)))
    return {"time": now.strftime("%H:%M"), "date": now.strftime("%Y-%m-%d")}


@tool(
    "get_weather",
    "Weather for a city (provider configured on the server)",
    {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
)
def get_weather(city: str, *, provider: Callable | None = None) -> dict:
    if provider is None:
        return {
            "ok": False,
            "error": "Weather provider unavailable",
            "city": city,
            "temp_c": None,
            "condition": None,
        }
    return {"ok": True, **provider(city)}


def schemas() -> list[dict]:
    return [v["schema"] for v in _REGISTRY.values()]


def call(name: str, **kwargs) -> dict:
    return _REGISTRY[name]["fn"](**kwargs)
