"""XiaoZhi v1 uses binary Opus with no additional packet header."""

import json


def parse(text):
    if len(text) > 32768:
        raise ValueError("Oversized control packet")
    msg = json.loads(text)
    if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
        raise TypeError("Expected a typed message")
    return msg


def features(msg):
    audio = msg.get("audio_params", {})
    caps = msg.get("features", {})
    if not isinstance(audio, dict) or not isinstance(caps, dict):
        raise TypeError("Bad audio or feature metadata")
    if (
        msg.get("version", 1) != 1
        or msg.get("transport", "websocket") != "websocket"
        or audio.get("format", "opus") != "opus"
        or audio.get("channels", 1) != 1
        or audio.get("sample_rate", 16000) != 16000
        or audio.get("frame_duration", 60) not in (20, 40, 60)
    ):
        raise ValueError("Unsupported voice format")
    return {key for key, enabled in caps.items() if enabled is True}


def valid_screen(name, data):
    if not isinstance(data, dict):
        return False
    if name == "card":
        text = data.get("text")
        return set(data) == {"text"} and isinstance(text, str) and 0 < len(text) <= 512
    if name == "wallpaper":
        return set(data) == {"slot"} and type(data["slot"]) is int and 0 <= data["slot"] <= 6
    if name == "weather":
        return (
            set(data) == {"temp_c"}
            and type(data["temp_c"]) in (int, float)
            and -100 <= data["temp_c"] <= 100
        )
    return False


def caption_text(text):
    """Fit the latest complete words into the board's 1024-byte UTF-8 field."""
    line = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    data = line.encode("utf-8")
    if len(data) <= 1024:
        return line
    tail = data[-1024:].decode("utf-8", "ignore")
    if data[-1025] != 32 and " " in tail:
        tail = tail.partition(" ")[2]
    return tail.lstrip()
