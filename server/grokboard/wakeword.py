"""Wake phrase settings (chosen in the web dashboard, applied on the device).

Modes:
- preset:  a stock WakeNet9 model (on-device, lowest CPU, best false-trigger rate). Changing it may
           require the device to download a new speech-model pack.
- custom:  a free English phrase run through MultiNet7 as a wake word (beta: higher CPU/PSRAM).
- verify:  a preset on the device plus a server-side check of the transcript before answering."""
from __future__ import annotations

import re

PRESETS = {
    "local_phrase": {"label": "Learned on device", "model": "local_template_v1"},
    "hi_esp": {"label": "Hi ESP", "model": "wn9_hiesp"},
    "ni_hao_xiaozhi": {"label": "Ni hao Xiaozhi", "model": "wn9_nihaoxiaozhi_tts"},
}
MODES = ("preset", "custom", "verify", "touch_only")
_CUSTOM_RE = re.compile(r"^[a-z][a-z' ]{2,30}[a-z]$")


def validate(mode: str, value: str | None) -> dict:
    if mode not in MODES:
        raise ValueError("unknown mode")
    if mode in ("preset", "verify"):
        if value not in PRESETS:
            raise ValueError("unknown preset")
        return {"mode": mode, "preset": value, "model": PRESETS[value]["model"]}
    if mode == "custom":
        phrase = (value or "").strip().lower()
        words = phrase.split()
        if not _CUSTOM_RE.match(phrase) or not 2 <= len(words) <= 4:
            raise ValueError("custom phrase must be 2-4 English words, letters only")
        return {"mode": "custom", "phrase": phrase, "model": "mn7_en"}
    return {"mode": "touch_only"}


def device_message(setting: dict, model_url: str | None = None, sha256: str | None = None) -> dict:
    """Message the server sends to the device over WSS when the setting changes."""
    msg = {"type": "settings", "wake": setting}
    if model_url:
        msg["wake"] = {**setting, "model_url": model_url, "model_sha256": sha256}
    return msg
