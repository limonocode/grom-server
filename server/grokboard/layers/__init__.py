"""Per-connection conversation policy. All private reads are scoped to one owner."""

from __future__ import annotations

import asyncio
import csv
import http.client
import re
from collections import OrderedDict

import httpx

from ..background import ResultQueue
from ..emotions import emotion_from_text
from . import actions
from .context import build, language, localized, persona_names, safety_check
from .extras import EXTRA_TOOLS
from .memory import invalidate_memory, record_topic, should_summarize

_TOOL_ERRORS = (
    ValueError,
    KeyError,
    PermissionError,
    TimeoutError,
    OSError,
    csv.Error,
    httpx.HTTPError,
    http.client.HTTPException,
    IndexError,
    TypeError,
)

__all__ = [
    "EXTRA_TOOLS",
    "Hooks",
    "invalidate_memory",
    "persona_names",
    "safety_check",
    "should_summarize",
]


class Hooks:
    def __init__(self, store, user_id, device_id, settings):
        self.store = store
        self.user_id = user_id
        self.device_id = device_id
        self.settings = settings
        self.say_queue = asyncio.Queue(maxsize=20)
        self.screen_call = None
        self.media_call = None
        self.device_call = None
        self.device_tools = set()
        self.providers = {}
        self.turn = 0
        self._receipts = OrderedDict()
        self._results = ResultQueue()
        self.results_ready = self._results.ready
        self._running = set()
        self.send_requested = False

    @property
    def memory_enabled(self):
        return self.settings.get("memory", True) is True

    def instructions(self):
        facts = self.store.facts(self.user_id) if self.memory_enabled else {}
        memory = self.store.items(self.user_id, "memory") if self.memory_enabled else {}
        return build(self.settings, facts, memory)

    def emotion(self, prefix):
        return emotion_from_text(prefix, language(self.settings).split("-")[0])

    def user(self, text):
        self.turn += 1
        redirect = safety_check(text, language(self.settings))
        permit = localized(self.settings).get(
            "telegram_request",
            r"^(?:please )?(?:send|forward|share)\b.{0,128}\btelegram\b",
        )
        self.send_requested = bool(
            not redirect and re.search(permit, text.strip(), re.IGNORECASE)
        )
        if not redirect and self.memory_enabled:
            self.store.add_turn(self.user_id, "user", text[:8192])
            offer = record_topic(self.store, self.user_id, self.settings, text)
            if offer:
                self._results.put(offer, self.turn)
        return redirect

    def assistant(self, text):
        if self.memory_enabled:
            self.store.add_turn(self.user_id, "assistant", text[:8192])
        return self.emotion(text)

    def schemas(self):
        return actions.schemas(self)

    async def call(self, name, arguments, call_id=""):
        schema = next((s for s in self.schemas() if s["name"] == name), None)
        if not schema or not actions.valid(schema, arguments):
            return {"ok": False, "error": "Unsupported tool or invalid arguments"}
        if call_id:
            if call_id in self._receipts:
                old_name, old_args, saved = self._receipts[call_id]
                if (old_name, old_args) == (name, arguments):
                    return saved
                return {"ok": False, "error": "Inconsistent tool call"}
            if len(self._receipts) >= 128:
                self._receipts.popitem(last=False)
            self._receipts[call_id] = (
                name,
                arguments,
                {"ok": False, "error": "Already in progress"},
            )
        try:
            async with asyncio.timeout(5):
                result = await actions.dispatch(self, name, arguments)
        except _TOOL_ERRORS:
            result = {"ok": False, "error": "Tool unavailable"}
        if call_id:
            self._receipts[call_id] = (name, arguments, result)
        return result

    def start(self, action):
        """Return promptly and save the future result for a free line."""
        if len(self._running) >= 4:
            return {"ok": False, "error": "Too many pending actions"}
        turn = self.turn

        async def run():
            try:
                async with asyncio.timeout(25):
                    text = await action()
                if not isinstance(text, str) or not text:
                    raise ValueError("No result")
            except _TOOL_ERRORS:
                text = "I could not complete the request."
            self._results.put(text[:3500], turn)

        task = asyncio.create_task(run())
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        return {"ok": True, "status": "started"}

    def drain(self):
        """The gateway calls this only after playback has finished."""
        return self._results.drain(self.turn)

    async def aclose(self):
        running = list(self._running)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        self.drain()
