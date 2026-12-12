"""One optional PCM source, subordinate to the conversation and idle timer."""

import asyncio
from contextlib import suppress

from .opus import Encoder
from .playback import Playback


class Media:
    def __init__(self, session):
        self.session = session
        self.stream = self.task = self.reply = None

    async def request(self, stream):
        await self.stop()
        self.stream = stream
        return True

    async def stop(self, notify=True):
        task, self.task = self.task, None
        stream, self.stream = self.stream, None
        reply, self.reply = self.reply, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if reply:
            await reply.cancel(notify)
        if stream and hasattr(stream, "aclose"):
            with suppress(OSError, TimeoutError):
                await asyncio.wait_for(stream.aclose(), 1)

    async def start_if_ready(self):
        if self.task and self.task.done():
            await self.stop()
        if self.stream is not None and not self.task:
            self.reply = Playback(self.session, interactive=False)
            self.task = asyncio.create_task(self.run(self.stream, self.reply))

    @staticmethod
    async def run(stream, reply):
        with Encoder(16000) as enc:
            async for pcm in stream:
                if not isinstance(pcm, bytes) or len(pcm) != 1920:
                    break
                await reply.put(enc.encode(pcm))
        await reply.finish()
