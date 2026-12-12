"""Per-device settings stored in the database (devices.settings_json) and applied to sessions."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from . import voices, wakeword


@dataclass
class DeviceSettings:
    voice: str = voices.DEFAULT_VOICE
    language: str = "en"
    wake: dict = field(default_factory=lambda: wakeword.validate("preset", "ni_hao_xiaozhi"))
    persona: str = "default"

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict | None) -> DeviceSettings:
        s = cls(**(data or {}))
        s.voice = voices.normalize(s.voice)
        return s


def session_update(
    settings: DeviceSettings, instructions: str, tools: list | None = None
) -> dict:
    """Build the realtime session.update event from the device's stored settings."""
    return {
        "type": "session.update",
        "session": {
            "voice": voices.normalize(settings.voice),
            "instructions": instructions,
            "turn_detection": {"type": "server_vad"},
            "tools": tools or [],
            "audio": {"input": {"transcription": {"language_hint": settings.language}}},
        },
    }
