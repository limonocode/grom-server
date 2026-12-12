"""A small XiaoZhi device for the offline demo server, using HTTP and WS."""

import argparse
import asyncio
import json
import secrets
import statistics
import time
import wave
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import websockets

from grokboard.config import LOCAL
from grokboard.gateway.opus import Decoder, Encoder, duration_ms

AUDIO = Path(__file__).resolve().parents[2] / "tests/fixtures/audio"
OTA = "/xiaozhi/ota/"
API = "/api/v1/"


class Board:
    def __init__(self, url):
        url = url.rstrip("/")
        if urlsplit(url).hostname not in LOCAL or urlsplit(url).scheme != "http":
            raise ValueError("This runner only tests a local demo")
        self.base = url
        self.http = httpx.AsyncClient(base_url=url, trust_env=False, headers={"Origin": url})
        self.headers = {
            "Device-Id": "virtual-" + secrets.token_hex(8),
            "Client-Id": secrets.token_hex(12),
        }

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        try:
            if hasattr(self, "ident"):
                await self.http.delete(API + "devices/" + self.ident)
        finally:
            await self.http.aclose()

    async def pair(self):
        health = (await self.http.get("/healthz")).raise_for_status().json()
        if health["backend"] not in ("mock", "echo"):
            raise RuntimeError("Only offline audio permitted")
        auth = (await self.http.post(API + "auth/demo")).raise_for_status().json()
        self.http.headers["X-CSRF-Token"] = auth["csrf"]

        async def ota(extra=""):
            return await self.http.post(
                OTA + extra,
                headers=self.headers,
                json={"application": {"version": "2.4.2"}, "board": {"type": "vboard"}},
            )

        initial = (await ota()).raise_for_status().json()
        if (await ota("activate")).status_code != 202:
            raise RuntimeError("Device did not enter pairing mode")
        result = await self.http.post(
            API + "devices/bind", json={"code": initial["activation"]["code"]}
        )
        self.ident = result.raise_for_status().json()["id"]
        if (await ota("activate")).status_code != 200:
            raise RuntimeError("Device was not activated")
        link = (await ota()).raise_for_status().json()["websocket"]
        self.wsurl = link["url"]
        if self.wsurl != "ws://" + urlsplit(self.base).netloc + "/xiaozhi/v1/":
            raise RuntimeError("Unexpected device endpoint")
        self.headers.update(
            {"Authorization": "Bearer " + link["token"], "Protocol-Version": "1"}
        )

    async def send(self, kind, **kwargs):
        await self.socket.send(json.dumps(dict(type=kind, **kwargs)))

    async def read(self):
        msg = await asyncio.wait_for(self.socket.recv(), 6)
        return msg if isinstance(msg, bytes) else json.loads(msg)

    @asynccontextmanager
    async def talk(self, *, reject_wake=False, captions=False):
        async with websockets.connect(
            self.wsurl, additional_headers=self.headers, proxy=None
        ) as ws:
            self.socket = ws
            await self.send(
                "hello",
                version=1,
                transport="websocket",
                features={
                    "settings": True,
                    **({"captions": True, "skin": True} if captions else {}),
                },
                audio_params={
                    "format": "opus",
                    "sample_rate": 16000,
                    "channels": 1,
                    "frame_duration": 60,
                },
            )
            hello = await self.read()
            if hello["type"] != "hello" or hello["audio_params"]["sample_rate"] != 24000:
                raise RuntimeError("Invalid server hello")
            self.settings = await self.read()
            if self.settings["type"] != "settings":
                raise RuntimeError("Missing settings")
            await self.send(
                "settings_ack",
                ok=not reject_wake,
                error="model unavailable" if reject_wake else "",
            )
            await self.ping()
            yield self

    async def ping(self):
        await self.send("ping")
        event = await self.read()
        if not isinstance(event, dict) or event["type"] != "pong":
            raise RuntimeError("Unexpected data between turns")

    async def speak(self, name, pace=False):
        await self.send("listen", state="start", mode="manual")
        with wave.open(str(AUDIO / (name + ".wav"))) as source, Encoder(16000) as enc:
            if (source.getframerate(), source.getsampwidth(), source.getnchannels()) != (
                16000,
                2,
                1,
            ):
                raise ValueError("Invalid audio fixture")
            while chunk := source.readframes(960):
                await self.socket.send(enc.encode(chunk.ljust(1920, b"\0")))
                if pace:
                    await asyncio.sleep(0.06)
        self.end = time.monotonic()
        await self.send("listen", state="stop")

    async def listen(self, *, interrupt=False, first=None):
        started = False
        frames = samples = 0
        nonzero = False
        emotion = None
        with Decoder(24000) as dec:
            async with asyncio.timeout(12):
                while True:
                    event = await self.read()
                    if isinstance(event, bytes):
                        if not started or duration_ms(event) != 60:
                            raise RuntimeError("Unexpected audio")
                        if not frames:
                            t0 = time.monotonic()
                            if first:
                                first()
                            if interrupt:
                                await self.send("abort", reason="wake_word_detected")
                        pcm = dec.decode(event)
                        nonzero |= any(pcm)
                        samples += len(pcm) // 2
                        frames += 1
                        last = time.monotonic()
                    elif event["type"] == "llm":
                        emotion = event.get("emotion")
                    elif event["type"] == "tts":
                        if event["state"] == "start":
                            started = True
                        elif event["state"] == "stop":
                            if not frames:
                                raise RuntimeError("No audio")
                            return {
                                "frames": frames,
                                "samples": samples,
                                "nonzero": nonzero,
                                "emotion": emotion,
                                "first_ms": round((t0 - self.end) * 1000, 1),
                                "playback_ms": round((last - t0) * 1000, 1),
                            }


async def bench(url, turns=1, clients=1, pace=False):
    # Pair serially to avoid a burst of password or activation requests.
    from contextlib import AsyncExitStack

    async with AsyncExitStack() as stack:
        devices = []
        for _ in range(clients):
            device = await stack.enter_async_context(Board(url))
            await device.pair()
            devices.append(device)

        async def run(device):
            results = []
            async with device.talk():
                for index in range(turns):
                    await device.speak(
                        ("hello", "weather", "remember", "stop")[index % 4], pace=pace
                    )
                    result = await device.listen()
                    if not result["nonzero"]:
                        raise RuntimeError("Silent response")
                    results.append(result)
            return results

        groups = await asyncio.gather(*(run(device) for device in devices))
        rows = [r for group in groups for r in group]
        times = sorted(r["first_ms"] for r in rows)
        return {
            "clients": clients,
            "turns": len(rows),
            "p50_ms": statistics.median(times),
            "p90_ms": times[(len(times) * 90 - 1) // 100],
            "p95_ms": times[(len(times) * 95 - 1) // 100],
            "frames": sum(r["frames"] for r in rows),
            "scope": "offline, listen stop to first packet",
        }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default="http://127.0.0.1:8080")
    p.add_argument("--turns", type=int, default=1)
    p.add_argument("--clients", type=int, default=1)
    p.add_argument("--pace", action="store_true")
    args = p.parse_args()
    if not 1 <= args.clients <= 20 or args.turns < 1:
        p.error("Expected 1-20 clients and positive turns")
    print(json.dumps(asyncio.run(bench(**vars(args)))))
