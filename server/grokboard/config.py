"""Offline defaults. A key in the shell never enables paid calls by itself."""

import math
import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .voices import normalize

LOCAL = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class Config:
    backend: str = "mock"
    xai_api_key: str = field(default="", repr=False)
    realtime_url: str = "wss://api.x.ai/v1/realtime?model=grok-voice-3.0"
    mock_url: str = ""
    voice: str = "carina"
    idle_timeout_s: float = 90.0
    db_path: str = ":memory:"
    key_dir: str = ""
    master_key: bytes = field(default=b"", repr=False)
    public_url: str = "http://127.0.0.1:8080"
    samples_dir: str = "data/voice-samples"
    demo: bool = False

    def __post_init__(self):
        if self.backend not in {"mock", "live", "echo"}:
            raise ValueError("Invalid backend")
        if not math.isfinite(self.idle_timeout_s) or not 0 < self.idle_timeout_s <= 90:
            raise ValueError("Idle timeout must be in (0,90]")
        normalize(self.voice)
        u = urlsplit(self.public_url)
        if (
            not u.hostname
            or u.username
            or u.password
            or u.path
            or u.query
            or u.fragment
            or (u.scheme != "https" and not (u.scheme == "http" and u.hostname in LOCAL))
        ):
            raise ValueError("Use an HTTPS origin or plain HTTP on loopback")
        if self.demo and (
            u.hostname not in LOCAL or self.backend == "live" or self.db_path != ":memory:"
        ):
            raise ValueError("Demo requires loopback, offline audio and volatile storage")
        if self.mock_url:
            m = urlsplit(self.mock_url)
            if m.scheme != "ws" or m.hostname not in LOCAL or self.backend != "mock":
                raise ValueError("Mock endpoint must be a local WebSocket")
        if self.db_path != ":memory:" and len(self.master_key) != 32:
            raise ValueError("Persistent storage requires a 32-byte GB_MASTER_KEY (hex)")
        if self.backend == "live":
            live = urlsplit(self.realtime_url)
            if (
                not self.xai_api_key
                or live.scheme != "wss"
                or live.hostname != "api.x.ai"
                or live.username
                or live.password
                or live.path != "/v1/realtime"
            ):
                raise ValueError(
                    "Live mode needs an xAI key and the official realtime endpoint"
                )
        elif self.xai_api_key:
            raise ValueError("Do not provide a key to offline backends")

    @classmethod
    def from_env(cls, *, demo=False):
        env = os.environ.get
        backend = "mock" if demo else env("GB_BACKEND", "mock")
        return cls(
            backend=backend,
            demo=demo,
            xai_api_key=env("XAI_API_KEY", "") if backend == "live" else "",
            realtime_url=env("XAI_REALTIME_URL", cls.realtime_url),
            voice=env("XAI_VOICE", cls.voice),
            idle_timeout_s=float(env("GROKBOARD_IDLE_TIMEOUT_S", "90")),
            db_path=":memory:" if demo else env("GROKBOARD_DB", cls.db_path),
            master_key=b"" if demo else bytes.fromhex(env("GB_MASTER_KEY", "")),
            key_dir=env("GB_KEY_DIR", ""),
            samples_dir=env("GB_SAMPLE_DIR", cls.samples_dir),
            public_url=cls.public_url
            if demo
            else env("OTA_PUBLIC_URL", cls.public_url).rstrip("/"),
        )
