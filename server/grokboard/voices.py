"""xAI voice catalog, per-device voice choice and cached English voice samples.

Catalog source: docs.x.ai, Text to Speech > Voices (checked 2026-12-12). The live list is
GET https://api.x.ai/v1/tts/voices; the server refreshes the catalog from it and falls back to this
snapshot. Voice IDs are case-insensitive. Samples cost API balance, so they are generated once per
(voice, text) and served from disk afterwards."""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Callable
from pathlib import Path

DEFAULT_VOICE = "carina"
SAMPLE_TEXT = (
    "Hi! I'm your desk companion. Ask me anything, or just tell me how your day went."
)

# (voice_id, description) as listed on docs.x.ai
CATALOG: tuple[tuple[str, str], ...] = (
    ("carina", "Soft, empathetic, and soothing"),
    ("zagan", "Powerful, dramatic, and unmistakable"),
    ("helix", "Bold, dynamic, and adrenaline-fueled"),
    ("orion", "Rich, cinematic, and resonant"),
    ("luna", "Gentle, patient, and deeply nurturing"),
    ("iris", "Friendly, upbeat, and naturally charming"),
    ("altair", "Elegant, refined, and effortlessly premium"),
    ("zenith", "Sharp, focused, and driven"),
    ("perseus", "Strong, confident, and trustworthy"),
    ("helios", "Upbeat, energetic, and endlessly versatile"),
    ("lux", "Grounded, calm, and quietly wise"),
    ("kepler", "Inventive, forward-thinking, and charismatic"),
    ("rigel", "Precise, professional, and calmly confident"),
    ("cosmo", "Bright, curious, and easy to follow"),
    ("celeste", "Compassionate, confident, and reassuring"),
    ("ursa", "Friendly, warm, and steadfast"),
    ("sirius", "Quick-witted, clever, and playful"),
    ("lumen", "Warm, articulate, and engaging"),
    ("castor", "Charismatic, down-to-earth, and easygoing"),
    ("naksh", "Warm, thoughtful, and wise"),
    ("atlas", "Confident, commanding, and reassuring"),
    ("aurora", "Serene, steady, and radiant"),
    ("liora", "Calm, grounded, and luminous"),
    ("ara", "Warm and friendly"),
    ("eve", "Energetic and upbeat"),
    ("leo", "Authoritative and strong"),
    ("rex", "Confident and clear"),
    ("sal", "Smooth and balanced"),
)

VOICE_IDS = tuple(v for v, _ in CATALOG)


def normalize(voice_id: str) -> str:
    v = (voice_id or "").strip().lower()
    if v not in VOICE_IDS:
        raise ValueError(f"unknown voice: {voice_id!r}")
    return v


class SampleCache:
    """Generate each (voice, text) sample once via an injected TTS function, then serve from disk."""

    def __init__(self, directory: Path, tts: Callable[[str, str], bytes]):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.tts = tts
        self.generated = 0

    def path_for(self, voice_id: str, text: str = SAMPLE_TEXT) -> Path:
        h = hashlib.sha256(f"{normalize(voice_id)}|{text}".encode()).hexdigest()[:16]
        return self.dir / f"{normalize(voice_id)}-{h}.mp3"

    def get(self, voice_id: str, text: str = SAMPLE_TEXT) -> Path:
        p = self.path_for(voice_id, text)
        if not p.exists():
            data = self.tts(normalize(voice_id), text)
            tmp = p.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(p)
            self.generated += 1
        return p


def available(directory):
    """Intersect the known public presets with the most recent good catalog."""
    try:
        ids = json.loads((Path(directory) / "public.json").read_text())
        if isinstance(ids, list):
            return tuple(v for v in VOICE_IDS if v in ids) or VOICE_IDS
    except (OSError, ValueError):
        pass
    return VOICE_IDS


def sync(directory, key, client, *, limit=0):
    """Refresh public presets. Only explicit CLI calls may spend on previews."""
    if not key or not 0 <= limit <= len(VOICE_IDS):
        raise ValueError("Check credentials and preview limit")
    headers = {"Authorization": "Bearer " + key}
    endpoint = "https://api.x.ai/v1/tts"
    response = client.get(endpoint + "/voices", headers=headers)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("voices"), list):
        raise TypeError("Invalid voice list")
    remote = {
        str(row.get("voice_id", "")).lower()
        for row in payload["voices"]
        if isinstance(row, dict)
    }
    public = [v for v in VOICE_IDS if v in remote]
    if not public:
        raise ValueError("No matching public voice")

    def tts(voice, text):
        resp = client.post(
            endpoint, headers=headers, json={"voice_id": voice, "language": "en", "text": text}
        )
        resp.raise_for_status()
        audio = resp.content
        if not (
            1024 <= len(audio) <= 2_000_000
            and (audio.startswith(b"ID3") or (audio[0] == 255 and audio[1] & 224 == 224))
        ):
            raise ValueError("Invalid MP3")
        return audio

    cache = SampleCache(directory, tts)
    path = cache.dir / "public.json"
    with tempfile.NamedTemporaryFile(dir=cache.dir, delete=False) as out:
        out.write(json.dumps(public).encode())
    Path(out.name).replace(path)
    for voice in public:
        if cache.generated >= limit:
            break
        cache.get(voice)
    return {
        "matched": len(public),
        "generated": cache.generated,
        "cached": sum(cache.path_for(v).is_file() for v in public),
    }


def refresh(config, limit=0):
    import httpx

    if config.backend != "live" or config.demo:
        raise ValueError("Set live backend and key for a catalog refresh")
    with httpx.Client(timeout=15, follow_redirects=False) as client:
        return sync(config.samples_dir, config.xai_api_key, client, limit=limit)
