"""One response at a time, with backpressure and cancellable playback."""

import asyncio
import math
import os
import re
import struct
import wave
from pathlib import Path

from .opus import BoardAudio, Encoder, duration_ms

FRAME_MS = 60


def chime():
    """A synthetic 1.2 s test signal, explicitly not a spoken reply."""
    with Encoder(24000) as enc:
        for i in range(20):
            hz = 440 if i < 10 else 660
            pcm = struct.pack(
                "<1440h",
                *(int(2700 * math.sin(2 * math.pi * hz * j / 24000)) for j in range(1440)),
            )
            yield enc.encode(pcm)


def prompt_file(language):
    base = language.split("-")[0].lower()
    folder = os.getenv("GB_PROMPT_DIR")
    if folder and re.fullmatch("[a-z]{2,3}", base):
        path = Path(folder) / (base + "-retry.wav")
        if path.is_file():
            return path
    return Path(__file__).with_name("retry.wav")


def retry_phrase(language="en"):
    with (
        wave.open(str(prompt_file(language)), "rb") as wav,
        Encoder() as enc,
    ):
        while frame := wav.readframes(960):
            yield enc.encode(frame.ljust(1920, b"\0"))


class Playback:
    """Finish means that the board has had time to play even the final packet."""

    def __init__(self, session, *, interactive=True):
        self.session = session
        self.interactive = interactive
        self.queue = asyncio.Queue(maxsize=24)
        self.ready = asyncio.Event()
        self.row = None
        self.text = ""
        self.turn = None
        self.buffered_ms = self.played_ms = self.visible = 0
        self.complete = False
        self.started = False
        self.task = asyncio.create_task(self._run())

    async def put(self, packet):
        if self.task.done():
            await self.task
        if packet is not None and self.interactive and self.row is None:
            self.row = self.session.measure.first_audio()
        if packet is not None and self.session.captions:
            self.buffered_ms += duration_ms(packet)
        await self.queue.put(packet)
        # Buffer at most three frames, with a deadline for a slow first burst.
        if self.queue.qsize() >= 3 or packet is None:
            self.ready.set()

    async def reveal(self, final=False):
        """Use played audio as a clock, never the arrival rate of text deltas."""
        if not self.text or self.turn is None:
            return
        if final:
            prefix = self.text
        else:
            # Until response.done, the provider has no word timestamps or final
            # duration. Reveal roughly 15 characters/s and at least a first word.
            target = 1 + self.played_ms * 15 // 1000
            if self.complete:
                target = int(len(self.text) * self.played_ms / max(self.buffered_ms, 1))
            self.visible = max(self.visible, target)
            prefix = self.text[: self.visible]
            if len(prefix) < len(self.text):
                boundary = self.text.rfind(" ", 0, self.visible + 1)
                if boundary > 0:
                    prefix = self.text[:boundary]
                else:
                    word = self.text.partition(" ")[0]
                    if len(word) <= 16:
                        prefix = word
        await self.session.caption("assistant", prefix, self.turn)

    async def _run(self):
        packet = await self.queue.get()
        if packet is None:
            return
        try:
            await asyncio.wait_for(self.ready.wait(), 0.06)
        except TimeoutError:
            pass
        s = self.session
        if s.captions and self is s.playback:
            await s.begin_caption()
            self.turn = s.caption_turn
        await s.send("llm", emotion=s.hooks.emotion(self.text), text="")
        timing = {}
        if self.row and "timing" in s.features:
            timing["turn_id"] = self.row["turn_id"]
        await s.send("tts", state="start", **timing)
        self.started = True
        await s.send("tts", state="sentence_start", text="" if s.captions else self.text)
        with BoardAudio(FRAME_MS) as audio:
            while True:
                frames = audio.finish() if packet is None else audio.push(packet)
                for frame in frames:
                    await s.ws.send_bytes(frame)
                    s.measure.sent(self.row)
                    self.played_ms += FRAME_MS
                    if self.turn is not None and self.played_ms % 120 == FRAME_MS:
                        await self.reveal()
                    if self.interactive:
                        s.touch()
                    await asyncio.sleep(FRAME_MS / 1000)
                if packet is None:
                    break
                packet = await self.queue.get()

    async def finish(self, *, tool_pending=False):
        self.complete = True
        await self.put(None)
        await self.task
        if self.text:
            self.session.hooks.assistant(self.text)
        if self.started:
            await self.reveal(final=True)
            self.session.tool_resume = tool_pending
            await self.session.send("tts", state="stop")
            self.started = False

    async def cancel(self, notify=True):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        if self.started and notify:
            self.started = False
            await self.session.send("tts", state="stop")
