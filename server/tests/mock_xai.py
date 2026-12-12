"""Loopback-only xAI simulator. Outputs are scripted, never speech recognition."""

import asyncio
import base64
import json
import math
import struct

import websockets

from grokboard.gateway.opus import Encoder


class MockRealtimeServer:
    def __init__(
        self,
        reply_text="Hello! I can hear you.",
        tool_call=None,
        *,
        binary=False,
        hold_done=False,
        frames=20,
        frame_ms=60,
        audio_first=False,
        transcript="Hello",
        drop_once=False,
    ):
        self.reply_text, self.tool_call = reply_text, tool_call
        self.binary, self.frames, self.frame_ms = binary, frames, frame_ms
        self.audio_first, self.transcript = audio_first, transcript
        self.drop_once = drop_once
        self.partial_transcripts = []
        self.received = []
        self.audio_bytes = 0
        self.allow_done = asyncio.Event()
        if not hold_done:
            self.allow_done.set()
        self.connected = 0
        self.all_closed = asyncio.Event()
        self.paths = []
        self.server = None
        self.url = ""

    async def start(self):
        self.server = await websockets.serve(self._handler, "127.0.0.1", 0)
        self.url = f"ws://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"
        return self

    async def stop(self):
        self.allow_done.set()
        self.server.close()
        await self.server.wait_closed()

    async def _reply(self, ws, text, binary, tool=None):
        async def send(kind, **kwargs):
            await ws.send(json.dumps({"type": kind, **kwargs}))

        await send("response.created")
        if not self.audio_first:
            await send("response.output_audio_transcript.delta", delta=text)
        if binary:
            n = self.frame_ms * 24
            samples = struct.pack(
                f"<{n}h", *(int(8000 * math.sin(math.pi * i / 24)) for i in range(n))
            )
            with Encoder(24000) as enc:
                for _ in range(self.frames):
                    await ws.send(enc.encode(samples))
        else:
            await send(
                "response.output_audio.delta",
                delta=base64.b64encode(b"\x00\x01" * 2400).decode(),
            )
        if self.audio_first:
            await send("response.output_audio_transcript.delta", delta=text)
        if tool:
            await send(
                "response.function_call_arguments.done",
                call_id="call_1",
                name=tool["name"],
                arguments=json.dumps(tool.get("arguments", {})),
            )
        await self.allow_done.wait()
        await send("response.done", input_audio_bytes=self.audio_bytes)

    async def _handler(self, ws):
        self.connected += 1
        self.all_closed.clear()
        self.paths.append(ws.request.path)
        reply = None
        binary = self.binary
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    self.audio_bytes += len(raw)
                    continue
                ev = json.loads(raw)
                self.received.append(ev)
                kind = ev["type"]
                if kind == "session.update":
                    binary |= (
                        ev["session"].get("audio", {}).get("output", {}).get("transport")
                        == "binary"
                    )
                    await ws.send(
                        json.dumps(
                            {
                                "type": "session.updated",
                                "session": ev["session"],
                                "conversation_id": "test-conversation",
                            }
                        )
                    )
                elif kind == "input_audio_buffer.append":
                    self.audio_bytes += len(base64.b64decode(ev["audio"]))
                elif kind == "input_audio_buffer.commit":
                    if self.drop_once:
                        self.drop_once = False
                        await ws.close()
                        return
                    for value in self.partial_transcripts:
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "conversation.item.input_audio_transcription.updated",
                                    "transcript": value,
                                }
                            )
                        )
                    await ws.send(
                        json.dumps(
                            {
                                "type": "conversation.item.input_audio_transcription.completed",
                                "transcript": self.transcript,
                            }
                        )
                    )
                    reply = asyncio.create_task(
                        self._reply(ws, self.reply_text, binary, self.tool_call)
                    )
                elif kind == "response.cancel" and reply:
                    reply.cancel()
                    await asyncio.gather(reply, return_exceptions=True)
                    self.allow_done.set()
                    # Simulate one in-flight packet after cancellation.
                    if binary:
                        with Encoder(24000) as enc:
                            await ws.send(enc.encode(bytes(2880)))
                    await ws.send(
                        json.dumps(
                            {
                                "type": "response.done",
                                "response": {"status": "cancelled"},
                            }
                        )
                    )
                elif (
                    kind == "conversation.item.create"
                    and ev["item"]["type"] == "force_message"
                ):
                    reply = asyncio.create_task(
                        self._reply(ws, ev["item"]["content"][0]["text"], binary)
                    )
                elif kind == "response.create":
                    reply = asyncio.create_task(self._reply(ws, "Done.", binary))
        except websockets.ConnectionClosed:
            pass
        finally:
            if reply:
                reply.cancel()
                await asyncio.gather(reply, return_exceptions=True)
            self.connected -= 1
            if not self.connected:
                self.all_closed.set()
