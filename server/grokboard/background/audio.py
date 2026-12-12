"""One-way audio sources for the board. No shell, model-supplied paths or URLs."""

import asyncio
import os
import shutil
import wave
from contextlib import suppress
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import httpx

SAMPLES = 960
FRAME_BYTES = 2 * SAMPLES
MAX_FRAMES = 15 * 60 * 1000 // 60


def streams(enabled, *, network=False):
    result = {}
    if os.getenv("GB_AUDIO_DIR"):
        folder = Path(os.environ["GB_AUDIO_DIR"])
        for kind, allowed in {
            "ambient": ("rain", "stream"),
            "radio": ("groove", "drone"),
        }.items():
            if kind not in enabled:
                continue
            clips = {}
            for preset in allowed:
                path = folder / (preset + ".wav")
                if path.is_file() and not path.is_symlink():
                    clips[preset] = partial(ambient, path)
            if clips:
                result[kind + "_streams"] = clips
    if network and "radio" in enabled and shutil.which("ffmpeg"):
        for preset in ("groove", "drone"):
            url = os.getenv(f"GB_RADIO_{preset.upper()}_URL", "")
            try:
                parsed = urlsplit(url)
                valid = (
                    parsed.scheme == "https"
                    and parsed.hostname
                    and not parsed.username
                    and not parsed.password
                    and not parsed.fragment
                    and parsed.port in (None, 443)
                )
            except ValueError:
                continue
            if valid:
                result.setdefault("radio_streams", {}).setdefault(
                    preset, partial(radio, url)
                )
    return result


async def ambient(path):
    """Loop a trusted recording, providing complete mono 16 kHz frames."""
    with wave.open(str(path), "rb") as clip:
        if clip.getparams()[:3] != (1, 2, 16000) or clip.getnframes() < SAMPLES:
            raise ValueError("Invalid ambient recording")
        for _ in range(MAX_FRAMES):
            frame = clip.readframes(SAMPLES)
            if len(frame) < FRAME_BYTES:
                clip.rewind()
                frame += clip.readframes((FRAME_BYTES - len(frame)) // 2)
            if len(frame) != FRAME_BYTES:
                raise ValueError("Truncated recording")
            yield frame


async def radio(url, *, transport=None):
    """Fetch one trusted MP3 stream. FFmpeg only receives bytes through stdin."""
    async with (
        httpx.AsyncClient(transport=transport, timeout=8, trust_env=False) as client,
        client.stream("GET", url) as response,
    ):
        response.raise_for_status()
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "mp3",
            "-i",
            "pipe:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

        async def feed():
            try:
                async for part in response.aiter_bytes(chunk_size=8192):
                    proc.stdin.write(part)
                    await proc.stdin.drain()
            finally:
                proc.stdin.close()

        feeding = asyncio.create_task(feed())
        try:
            for index in range(MAX_FRAMES):
                try:
                    frame = await asyncio.wait_for(
                        proc.stdout.readexactly(FRAME_BYTES), 12
                    )
                except asyncio.IncompleteReadError:
                    if index == 0:
                        raise ValueError("Undecodable stream") from None
                    break
                yield frame
        finally:
            feeding.cancel()
            await asyncio.gather(feeding, return_exceptions=True)
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
            await proc.communicate()


async def playable(hooks, factory):
    """Report source failures to the same conversation after a queued start."""
    source = factory()
    try:
        async for part in source:
            yield part
    except (OSError, EOFError, wave.Error, httpx.HTTPError, ValueError):
        hooks._results.put(
            "Playback stopped because the source is unavailable.", hooks.turn
        )
    finally:
        await source.aclose()
