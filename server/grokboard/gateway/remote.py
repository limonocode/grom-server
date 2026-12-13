"""One upstream socket per conversation. Drop old sockets on explicit abort."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress

import websockets

from ..background.agent import voice_tools
from ..layers.context import language, localized
from ..realtime import RealtimeBridge
from .playback import Playback, retry_phrase
from .timing import ms

NETWORK_ERRORS = (OSError, TimeoutError, websockets.WebSocketException)


class Redirect(Exception):
    """Move a priority reply onto a clean channel, away from late audio."""


class Remote:
    def __init__(self, session):
        self.s = session
        self.rt = None
        self.task = None
        self.inbox = asyncio.Queue(maxsize=128)
        self.busy = False
        self.proactive = False
        self.finishing = None

    def connect(self):
        s = self.s
        live = s.config.backend == "live"
        rt = RealtimeBridge(
            s.config.realtime_url if live else s.config.mock_url,
            s.config.xai_api_key if live else "",
            voice=s.settings.get("voice", s.config.voice),
            language=s.settings.get("language", "en"),
            reasoning=s.settings.get("reasoning", "none"),
            speed=s.settings.get("speed", 1.0),
            keyterms=s.settings.get("keyterms", localized(s.settings).get("keyterms", ())),
            instructions=s.hooks.instructions(),
            tools=voice_tools(s),
            live=live,
            binary=True,
            conversation_id=s.conversation_id,
            elapsed=self.elapsed,
        )
        if s.captions:
            rt.session["audio"]["input"]["transcription"]["model"] = "grok-transcribe"
        return rt

    def elapsed(self, seconds):
        self.s.hooks.realtime_seconds += seconds

    def start(self):
        self.task = asyncio.create_task(self.run())

    async def close(self, cancel):
        if not self.task.cancelling():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        if self.rt and self.rt.ws:
            self.s.conversation_id = self.rt.conversation_id
            if cancel:
                with suppress(*NETWORK_ERRORS):
                    await asyncio.wait_for(self.rt.cancel(), 0.5)
            await self.rt.close()

    def enqueue(self, payload):
        if self.task.done():
            return
        try:
            self.inbox.put_nowait(payload)
        except asyncio.QueueFull as exc:
            raise ValueError("Upstream audio backlog") from exc

    async def write(self):
        while True:
            payload = await self.inbox.get()
            if isinstance(payload, tuple):
                pcm, row = payload
                await self.rt.send_audio(pcm)
                if row is not None:
                    row["last_voice_tx_ms"] = ms()
            elif payload is None:
                await self.rt.commit()
            elif isinstance(payload, str):
                await self.rt.force_message(payload)
            else:
                await self.rt.send(payload)

    async def run(self):
        """One consumer per direction. Never replay a possibly executed tool."""
        forced = None
        try:
            while True:
                self.rt = self.connect()
                await self.rt.__aenter__()
                if forced:
                    await self.rt.force_message(forced, interruptible=False)
                self.failed = asyncio.get_running_loop().create_future()
                tasks = [
                    self.failed,
                    asyncio.create_task(self.write()),
                    asyncio.create_task(self.read()),
                ]
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                    raise ConnectionError("Voice connection ended")
                except Redirect as replacement:
                    if forced:
                        raise ValueError("Unexpected second priority redirect")
                    forced = str(replacement)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    await self.stop_finishing()
                # Cancel before discarding the socket. Binary packets have no
                # response id, so they cannot be reliably filtered in place.
                await self.s.discard_playback()
                with suppress(*NETWORK_ERRORS):
                    await asyncio.wait_for(self.rt.cancel(), 0.5)
                await self.rt.close()
                self.s.conversation_id = None
                self.inbox = asyncio.Queue(maxsize=128)
        except (*NETWORK_ERRORS, ValueError, KeyError, TypeError):
            if self.rt:
                self.s.conversation_id = self.rt.conversation_id
                await self.rt.close()
            await self.s.discard_playback()
            self.s.listening = self.s.received = False
            self.s.last_voice = None
            self.busy = True
            await self.s.play(
                retry_phrase(language(self.s.settings)),
                localized(self.s.settings).get("retry", "Please try again."),
                interactive=False,
            )
            self.busy = False

    def reply(self):
        if self.s.playback is None:
            self.s.playback = Playback(self.s, interactive=not self.proactive)
        return self.s.playback

    async def user(self, text):
        if not text:
            return
        self.s.last_voice = None
        self.s.received = False
        self.busy = True
        text = text[:8192]
        await self.s.caption("user", text)
        await self.s.send("stt", text=text)
        replacement = self.s.hooks.user(text)
        if replacement:
            raise Redirect(replacement)

    async def stop_finishing(self):
        if self.finishing:
            self.finishing.cancel()
            await asyncio.gather(self.finishing, return_exceptions=True)
            self.finishing = None

    async def finish(self, calls):
        # Draining the paced speaker may take more than a second. Continue
        # reading VAD events so speech_started can still interrupt the tail.
        if self.s.playback:
            await self.s.playback.finish(tool_pending=bool(calls))
            self.s.playback = None
        if calls:
            for call_id, call in calls.items():
                await self.output(call_id, call)
            await self.rt.send({"type": "response.create"})
        else:
            self.busy = self.proactive = False
            self.s.tool_resume = False
            self.s.caption_pending = True

    def report_failure(self, task):
        if not task.cancelled() and task.exception() and not self.failed.done():
            self.failed.set_exception(task.exception())

    async def read(self):
        calls = {}
        partial = ""
        interrupted = False
        async for ev in self.rt.events():
            # The socket reader can have a packet ready when its supervisor is
            # cancelled. A detached reader must never start another playback.
            if self.s.bridge is not self:
                return
            kind = ev["type"]
            if kind == "error":
                raise ValueError("Realtime service declined this session")
            if kind == "input_audio_buffer.speech_started":
                self.s.touch()
                self.s.tool_resume = False
                interrupted = True
                await self.s.media.stop()
                await self.stop_finishing()
                self.busy = True
                self.proactive = False
                if self.s.playback:
                    self.s.caption_pending = True
                await self.s.discard_playback()
                await self.s.begin_caption()
                calls.clear()
                partial = ""
            elif kind == "input_audio_buffer.speech_stopped":
                self.s.last_voice = None
                self.busy = True
            elif kind.endswith("input_audio_transcription.updated"):
                # Provider sends a cumulative, possibly corrected transcript.
                partial = (ev.get("transcript") or ev.get("text") or "")[:8192]
                await self.s.caption("user", partial)
            elif kind.endswith("input_audio_transcription.completed"):
                await self.user(ev.get("transcript") or partial)
                partial = ""
            elif interrupted and kind != "response.created":
                # Discard late untagged audio and tool requests from the old turn.
                continue
            elif (
                kind == "response.created"
                or kind == "audio"
                or kind.endswith("audio_transcript.delta")
            ):
                if kind == "response.created":
                    interrupted = False
                    if self.finishing:
                        await self.finishing
                        self.finishing = None
                # A cumulative update can still be corrected after response.created.
                # Never store an interim caption or use it to authorize a tool.
                if partial and not self.s.captions:
                    await self.user(partial)
                    partial = ""
                self.busy = True
                self.s.last_voice = None
                if kind == "audio":
                    await self.reply().put(ev["packet"])
                elif kind.endswith("audio_transcript.delta"):
                    reply = self.reply()
                    reply.text = (reply.text + ev["delta"])[:16384]
            elif kind.endswith("audio_transcript.done") and ev.get("transcript"):
                self.reply().text = ev["transcript"][:16384]
            elif kind == "response.function_call_arguments.done":
                call_id = ev.get("call_id")
                if isinstance(call_id, str) and call_id and len(calls) < 16:
                    calls[call_id] = ev
            elif kind == "response.done":
                if ev.get("response", {}).get("status") in (
                    "cancelled",
                    "failed",
                    "incomplete",
                ):
                    interrupted = True
                    await self.s.discard_playback()
                    self.s.caption_pending = True
                    calls.clear()
                    self.busy = self.proactive = False
                elif self.finishing is None:
                    self.finishing = asyncio.create_task(self.finish(calls))
                    self.finishing.add_done_callback(self.report_failure)
                    calls = {}

    async def output(self, call_id, call):
        try:
            args = json.loads(call["arguments"])
            if not isinstance(args, dict) or not isinstance(call.get("name"), str):
                raise TypeError("Bad tool invocation")
            result = await self.s.hooks.call(call["name"], args, call_id=call_id)
        except (ValueError, KeyError, TypeError, TimeoutError):
            result = {"ok": False, "error": "Invalid or unavailable tool"}
        await self.rt.send(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": json.dumps(result),
                },
            }
        )
