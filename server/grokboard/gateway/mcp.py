"""Small JSON-RPC client limited to non-destructive controls on this board."""

import asyncio
import itertools

from .. import __version__
from ..background.agent import voice_tools

ALLOWED = {
    "self.audio_speaker.set_volume": "volume",
    "self.screen.set_brightness": "brightness",
    "self.get_device_status": None,
}


class DeviceTools:
    def __init__(self, session):
        self.session = session
        self.ids = itertools.count(1)
        self.pending = {}
        self.initializing = self.listing = None
        self.pages = 0

    async def request(self, method, params, ident):
        await self.session.send(
            "mcp",
            payload={"jsonrpc": "2.0", "id": ident, "method": method, "params": params},
        )

    async def initialize(self):
        self.session.hooks.device_tools = set()
        self.session.hooks.device_call = self.call
        self.initializing = next(self.ids)
        await self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "grok-board", "version": __version__},
            },
            self.initializing,
        )

    async def response(self, msg):
        if not isinstance(msg, dict) or type(msg.get("id")) is not int:
            return
        ident, result = msg["id"], msg.get("result")
        if ident in self.pending:
            future = self.pending.pop(ident)
            if not future.done():
                future.set_result(result)
            return
        if not isinstance(result, dict):
            return
        cursor = None
        if ident == self.initializing:
            self.initializing = None
        elif ident == self.listing:
            self.listing = None
            tools = result.get("tools", [])
            if not isinstance(tools, list):
                return
            for tool in tools:
                name = tool.get("name") if isinstance(tool, dict) else None
                if isinstance(name, str) and name in ALLOWED:
                    self.session.hooks.device_tools.add(name)
            cursor = result.get("nextCursor")
            if not cursor or not isinstance(cursor, str) or self.pages >= 8:
                if self.session.bridge:
                    self.session.bridge.enqueue(
                        {
                            "type": "session.update",
                            "session": {"tools": voice_tools(self.session)},
                        }
                    )
                return
        else:
            return
        self.pages += 1
        self.listing = next(self.ids)
        await self.request(
            "tools/list", {"cursor": cursor} if cursor else {}, self.listing
        )

    async def call(self, name, arguments):
        rejected = {"ok": False, "error": "Device control unavailable"}
        if name not in self.session.hooks.device_tools or name not in ALLOWED:
            return rejected
        key = ALLOWED[name]
        if set(arguments) != ({key} if key else set()):
            return rejected
        if key and (type(arguments[key]) is not int or not 0 <= arguments[key] <= 100):
            return rejected
        ident = next(self.ids)
        self.pending[ident] = future = asyncio.get_running_loop().create_future()
        try:
            await self.request(
                "tools/call", {"name": name, "arguments": arguments}, ident
            )
            result = await asyncio.wait_for(future, 3.0)
            if not isinstance(result, dict) or result.get("isError"):
                return rejected
            return {"ok": True, "content": result.get("content", [])}
        except TimeoutError:
            return rejected
        finally:
            self.pending.pop(ident, None)

    def close(self):
        for future in self.pending.values():
            if not future.done():
                future.set_result(None)
        self.pending.clear()
