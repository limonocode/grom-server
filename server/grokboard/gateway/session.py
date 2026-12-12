"""One accepted, authenticated device socket. All state belongs to this board."""

import asyncio
import secrets
import time
from collections import deque
from contextlib import suppress

from starlette.websockets import WebSocketDisconnect, WebSocketState

from ..session_guard import IdleGuard
from . import protocol
from .mcp import DeviceTools
from .media import Media
from .opus import Decoder
from .playback import Playback, chime
from .remote import Remote
from .timing import Timings


class Session:
    def __init__(self, ws, config, settings, hooks):
        self.ws, self.config, self.settings, self.hooks = ws, config, settings, hooks
        self.measure = Timings()
        hooks.timings = self.measure.rows
        hooks.realtime_seconds = 0.0
        self.id = secrets.token_hex(16)
        self.features = None
        self.captions = False
        self.caption_turn = 0
        self.caption_pending = True
        self.caption_lines = {}
        self.guard = IdleGuard(config.idle_timeout_s)
        self.touch()
        self.local = config.backend == "echo" or (
            config.backend == "mock" and not config.mock_url
        )
        self.listening = self.received = False
        self.tool_resume = False
        self.last_voice = None
        self.mode = "auto"
        self.recording = deque(maxlen=1500)
        self.decoder = Decoder(16000)
        self.playback = self.worker = None
        self.pending = deque(maxlen=16)
        self.bridge = self.conversation_id = None
        self.mcp = DeviceTools(self)
        self.media = Media(self)
        self.hooks.media_call = self.media.request
        self.interrupting = False

    def touch(self):
        self.guard.touch(time.monotonic())

    async def send(self, kind, **fields):
        await self.ws.send_json({**fields, "type": kind, "session_id": self.id})

    async def begin_caption(self):
        if not self.captions or not self.caption_pending or self.interrupting:
            return
        self.caption_pending = False
        self.caption_turn += 1
        self.caption_lines = {"user": ""}
        # A new turn clears both display lines even before the first ASR update.
        await self.send("caption", role="user", text="", turn_id=self.caption_turn)

    async def caption(self, role, text, turn=None):
        if not self.captions or self.interrupting:
            return
        if turn is not None and (self.caption_pending or turn != self.caption_turn):
            return
        if self.caption_pending:
            await self.begin_caption()
        line = protocol.caption_text(text)
        if self.caption_lines.get(role) != line:
            self.caption_lines[role] = line
            await self.send("caption", role=role, text=line, turn_id=self.caption_turn)

    async def screen(self, name, data):
        if not protocol.valid_screen(name, data):
            return False
        await self.send("screen", name=name, data=data)
        return True

    async def interrupt(self, notify=True):
        self.interrupting = True
        self.tool_resume = False
        self.caption_pending = True
        self.listening = self.received = False
        self.last_voice = None
        self.recording.clear()
        self.measure.current = None
        # Detach tasks before awaiting them. The idle guard must never join
        # a task that was intentionally cancelled by this control message.
        worker, self.worker = self.worker, None
        bridge, self.bridge = self.bridge, None
        if worker:
            worker.cancel()
        if bridge:
            bridge.task.cancel()
        try:
            await self.media.stop(notify)
            await self.discard_playback(notify)
        finally:
            if worker:
                await asyncio.gather(worker, return_exceptions=True)
            if bridge:
                await bridge.close(cancel=notify)
            self.interrupting = False

    async def discard_playback(self, notify=True):
        if self.playback:
            reply, self.playback = self.playback, None
            await reply.cancel(notify)

    def upstream(self):
        if not self.bridge or self.bridge.task.done():
            self.bridge = Remote(self)
            self.bridge.start()
        return self.bridge

    async def play(self, packets, text, interactive=True):
        reply = self.playback = Playback(self, interactive=interactive)
        reply.text = text
        for packet in packets:
            await reply.put(packet)
        await reply.finish()
        self.playback = None

    async def finish_input(self):
        self.listening = False
        self.last_voice = None
        if not self.local:
            if self.bridge and self.received and not self.bridge.busy:
                self.bridge.busy = True
                self.bridge.enqueue(None)
            self.received = False
            return
        if not self.recording:
            return
        recording = self.recording
        self.recording = deque(maxlen=1500)
        text = "Echo" if self.config.backend == "echo" else "Mock speech"
        await self.caption("user", text)
        await self.send("stt", text=text)
        replacement = self.hooks.user(text)
        if self.config.backend == "echo" and not replacement:
            packets, answer = recording, text
        else:
            packets, answer = chime(), replacement or "Hello! I can hear you."
        self.worker = asyncio.create_task(self.play(packets, answer))

    async def on_audio(self, packet):
        if not self.listening:
            return
        pcm = self.decoder.decode(packet)
        row = None
        if any(abs(s) > 320 for s in memoryview(pcm).cast("h")):
            self.touch()
            self.last_voice = time.monotonic()
            row = self.measure.voiced()
            if not self.playback:
                await self.begin_caption()
        self.received = True
        if self.local:
            self.recording.append(packet)
        else:
            self.upstream().enqueue((pcm, row))

    async def control(self, msg):
        kind = msg["type"]
        if self.features is None:
            if kind != "hello":
                raise ValueError("hello required")
            self.features = protocol.features(msg)
            self.captions = "captions" in self.features
            await self.send(
                "hello",
                transport="websocket",
                version=1,
                audio_params={
                    "format": "opus",
                    "channels": 1,
                    "sample_rate": 24000,
                    "frame_duration": 60,
                },
            )
            if "screen" in self.features:
                self.hooks.screen_call = self.screen
            if "settings" in self.features:
                await self.send("settings", **self.settings)
            if "mcp" in self.features:
                await self.mcp.initialize()
        elif kind == "mcp" and "mcp" in self.features:
            await self.mcp.response(msg.get("payload"))
        elif kind == "timing" and "timing" in self.features:
            self.measure.external_pair(msg)
        elif kind == "ping":
            await self.send("pong")
        elif kind == "settings_ack" and "settings" in self.features:
            if hasattr(self.hooks, "settings_ack"):
                self.hooks.settings_ack(msg.get("ok") is True, str(msg.get("error", ""))[:160])
        elif kind == "skin_changed" and {"settings", "skin"} <= self.features:
            if hasattr(self.hooks, "skin_changed"):
                self.hooks.skin_changed(msg.get("skin"))
        elif kind == "abort":
            await self.interrupt()
        elif kind == "listen":
            state = msg.get("state")
            if state == "start":
                # The board rearms immediately after a spoken tool preamble.
                # Keep the pending call and its follow-up on the same connection.
                if self.bridge and self.tool_resume and msg.get("mode") == "realtime":
                    self.tool_resume = False
                    self.mode = "realtime"
                    self.listening = True
                    return
                await self.media.stop()
                if self.local or self.playback or (self.bridge and self.bridge.busy):
                    await self.interrupt()
                if not self.local:
                    self.upstream()
                self.mode = msg.get("mode", "auto")
                self.caption_pending = True
                self.listening = True
            elif state == "stop" and self.listening:
                await self.finish_input()
            elif state == "detect":
                self.touch()

    async def receive(self):
        while True:
            data = await self.ws.receive()
            if data["type"] == "websocket.disconnect":
                return "disconnected"
            if data.get("text") is not None:
                await self.control(protocol.parse(data["text"]))
            elif self.features is not None and data.get("bytes") is not None:
                await self.on_audio(data["bytes"])
            else:
                raise ValueError("Expected device hello")

    async def tick(self):
        while True:
            await asyncio.sleep(min(0.05, self.config.idle_timeout_s / 3))
            now = time.monotonic()
            if self.interrupting:
                continue
            if self.guard.should_close(now):
                return "idle"
            if self.worker and self.worker.done():
                await self.worker
                self.worker = None
            if (
                self.config.backend != "live"
                and self.listening
                and self.mode != "manual"
                and self.last_voice
                and now - self.last_voice >= 0.6
            ):
                await self.finish_input()
            if self.bridge and self.bridge.task.done():
                await self.bridge.task
                self.bridge = None
            if (
                self.features is not None
                and not self.worker
                and not self.playback
                and not self.last_voice
                and not (self.bridge and self.bridge.busy)
            ):
                if not self.hooks.say_queue.empty():
                    self.pending.append(self.hooks.say_queue.get_nowait())
                self.pending.extend(self.hooks.drain())
                if not self.pending:
                    await self.media.start_if_ready()
                else:
                    await self.media.stop()
                    self.caption_pending = True
                    text = self.pending.popleft()
                    if self.local:
                        self.worker = asyncio.create_task(self.play(chime(), text, False))
                    else:
                        rt = self.upstream()
                        rt.busy = rt.proactive = True
                        rt.enqueue(text)


async def serve(ws, config, settings, hooks):
    session = Session(ws, config, settings, hooks)
    tasks = (
        asyncio.create_task(session.receive()),
        asyncio.create_task(session.tick()),
    )
    reason, code = "disconnected", 1000
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        reason = next(iter(done)).result()
    except (ValueError, KeyError, TypeError):
        reason, code = "error", 1008
    except (OSError, WebSocketDisconnect):
        pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await session.interrupt(notify=False)
        session.mcp.close()
        session.decoder.close()
        await hooks.aclose()
        if ws.application_state is WebSocketState.CONNECTED and reason != "disconnected":
            with suppress(OSError, WebSocketDisconnect):
                await ws.close(code=code, reason=reason)
    return reason
