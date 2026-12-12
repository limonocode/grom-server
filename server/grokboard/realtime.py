"""Realtime transport. The gateway consumes events(), never a complete reply."""

from __future__ import annotations

import base64
import json
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

import websockets


class _DirectConnection(websockets.connect):
    # A mock must stay on loopback. Live credentials may only go to api.x.ai.
    def process_redirect(self, exc):
        return exc


def _endpoint(url, api_key, live, conversation_id):
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None or parts.fragment:
        raise ValueError("Invalid realtime endpoint")
    if live:
        if (
            parts.scheme != "wss"
            or parts.hostname != "api.x.ai"
            or parts.port not in (443, None)
            or parts.path != "/v1/realtime"
            or not api_key
        ):
            raise ValueError("Live voice requires a key and the xAI realtime endpoint")
    elif (
        api_key
        or parts.scheme != "ws"
        or parts.hostname not in ("127.0.0.1", "::1", "localhost")
    ):
        raise ValueError("Mock voice requires a local websocket without credentials")
    query = dict(parse_qsl(parts.query))
    if live:
        query.setdefault("model", "grok-voice-3.0")
    if conversation_id:
        query["conversation_id"] = conversation_id
    return parts._replace(query=urlencode(query)).geturl()


class RealtimeBridge:
    def __init__(
        self,
        url: str,
        api_key: str,
        voice: str = "carina",
        instructions: str = "",
        tools: list | None = None,
        *,
        live=False,
        binary=False,
        language="en",
        reasoning="none",
        speed=1.0,
        keyterms=(),
        conversation_id=None,
        elapsed=None,
    ):
        self.url = _endpoint(url, api_key, live, conversation_id)
        self.api_key = api_key
        self.binary = binary
        self.conversation_id = conversation_id
        self.session = {
            "voice": voice,
            "instructions": instructions,
            "turn_detection": {"type": "server_vad"},
            "tools": tools or [],
            "resumption": {"enabled": True},
            "reasoning": {"effort": reasoning},
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": 16000},
                    "transport": "binary" if binary else "json",
                    "transcription": {
                        "language_hint": language,
                        "keyterms": list(keyterms),
                    },
                },
                "output": {
                    "format": (
                        {"type": "audio/opus"}
                        if binary
                        else {"type": "audio/pcm", "rate": 24000}
                    ),
                    "transport": "binary" if binary else "json",
                    "speed": speed,
                },
            },
        }
        self.ws = self.opened_at = None
        self.elapsed = elapsed

    async def __aenter__(self):
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        self.ws = await _DirectConnection(
            self.url,
            additional_headers=headers,
            proxy=None,
            compression=None,
            open_timeout=5,
            close_timeout=1,
            max_queue=16,
        )
        self.opened_at = time.monotonic()
        try:
            await self.send({"type": "session.update", "session": self.session})
        except BaseException:
            await self.close()
            raise
        return self

    async def close(self):
        if self.ws is not None:
            try:
                await self.ws.close()
            finally:
                if self.opened_at is not None:
                    opened_at, self.opened_at = self.opened_at, None
                    if self.elapsed:
                        self.elapsed(time.monotonic() - opened_at)

    async def __aexit__(self, *exc):
        await self.close()

    async def send(self, event: dict) -> None:
        await self.ws.send(json.dumps(event))

    async def send_audio(self, pcm16: bytes) -> None:
        if self.binary:
            await self.ws.send(pcm16)
        else:
            await self.send(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(pcm16).decode("ascii"),
                }
            )

    async def commit(self) -> None:
        await self.send({"type": "input_audio_buffer.commit"})

    async def cancel(self):
        await self.send({"type": "response.cancel"})

    async def force_message(self, text: str, interruptible: bool = True):
        await self.send(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "force_message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": text}],
                    "interruptible": interruptible,
                },
            }
        )

    async def events(self):
        async for raw in self.ws:
            if isinstance(raw, bytes):
                yield {"type": "audio", "packet": raw}
                continue
            ev = json.loads(raw)
            if not isinstance(ev, dict) or not isinstance(ev.get("type"), str):
                raise TypeError("Invalid realtime event")
            if ev["type"].endswith("audio.delta"):
                yield {
                    "type": "audio",
                    "packet": base64.b64decode(ev["delta"], validate=True),
                }
                continue
            if ev["type"] in (
                "conversation.created",
                "session.created",
                "session.updated",
            ):
                cid = (
                    ev.get("conversation_id")
                    or ev.get("conversation", {}).get("id")
                    or ev.get("session", {}).get("conversation_id")
                )
                if isinstance(cid, str) and len(cid) <= 256:
                    self.conversation_id = cid
            yield ev

    async def collect_response(self) -> dict:
        """Compatibility helper for legacy PCM tests only. Never concatenate Opus."""
        if self.binary:
            raise ValueError("Consume binary audio packets with events()")
        transcript, audio, calls = [], bytearray(), []
        async for ev in self.events():
            kind = ev["type"]
            if kind.endswith("audio_transcript.delta"):
                transcript.append(ev.get("delta", ""))
            elif kind == "audio":
                audio.extend(ev["packet"])
            elif kind == "response.function_call_arguments.done":
                calls.append(
                    {
                        "name": ev.get("name"),
                        "arguments": json.loads(ev.get("arguments") or "{}"),
                    }
                )
            elif kind == "response.done":
                return {
                    "transcript": "".join(transcript),
                    "audio": bytes(audio),
                    "tool_calls": calls,
                }
        raise ConnectionError("Realtime ended without response.done")
