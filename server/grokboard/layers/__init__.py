"""Per-connection conversation policy. All private reads are scoped to one owner."""

from __future__ import annotations

import asyncio
import csv
import http.client
import re
import time
from collections import OrderedDict
from uuid import uuid4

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
        self.jobs = None
        self._closed = False
        self._last_topic = None
        self.send_requested = False

    @property
    def memory_enabled(self):
        return self.settings.get("memory", True) is True

    def instructions(self):
        facts = self.store.facts(self.user_id) if self.memory_enabled else {}
        memory = self.store.items(self.user_id, "memory") if self.memory_enabled else {}
        memory["new_session"] = self.turn == 0
        if self.memory_enabled and self.settings.get("observer") is True:
            now = time.time()
            upcoming = sorted(
                (item["due_at"], item["text"][:160])
                for item in self.store.items(self.user_id, "reminders").values()
                if item.get("status", "pending") == "pending"
                and now < item.get("due_at", 0) <= now + 86400
            )
            memory["upcoming"] = [
                {"minutes": round((due - now) / 60), "event": event}
                for due, event in upcoming[:2]
            ]
        return build(self.settings, facts, memory, {tool["name"] for tool in self.schemas()})

    def emotion(self, prefix):
        return emotion_from_text(prefix, language(self.settings).split("-")[0])

    def user(self, text):
        self.turn += 1
        self._last_topic = None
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
            self._last_topic = time.time()
            offer = record_topic(
                self.store, self.user_id, self.settings, text, now=self._last_topic
            )
            if offer:
                self._results.put(offer, self.turn)
        return redirect

    def assistant(self, text):
        if self.memory_enabled:
            self.store.add_turn(self.user_id, "assistant", text[:8192])
            if self._last_topic is not None:
                rows = self.store.items(self.user_id, "memory").get("recent", [])
                for row in reversed(rows):
                    if row["ts"] == self._last_topic:
                        row["reply"] = text.strip()[:160]
                        self.store.put(self.user_id, "memory", "recent", rows)
                        break
                self._last_topic = None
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

    def pending_count(self):
        if self.jobs is None:
            return len(self._running)
        return sum(owner == self.user_id for owner, _, _ in self.jobs.values())

    def may_save(self, kind):
        if not self.memory_enabled:
            return False
        if self.jobs is None:
            return True
        try:
            settings = self.store.get_settings(self.user_id, self.device_id)
        except PermissionError:
            return False
        return settings.get("memory", True) is True and (
            kind not in EXTRA_TOOLS or kind in settings.get("extras", ())
        )

    def start(self, action, *, kind="task", timeout=65):
        """Keep opted-in work alive after disconnect, within owner and server limits."""
        if (
            self._closed
            or self.pending_count() >= 4
            or (self.jobs is not None and len(self.jobs) >= 32)
        ):
            return {"ok": False, "error": "Too many pending actions"}
        turn = self.turn
        detached = self.jobs is not None and self.memory_enabled
        key = uuid4().hex

        async def run():
            if detached and not self.may_save(kind):
                return
            status = "completed"
            try:
                async with asyncio.timeout(timeout):
                    text = await action()
                if not isinstance(text, str) or not text:
                    raise ValueError("No result")
            except _TOOL_ERRORS:
                status = "failed"
                text = localized(self.settings).get(
                    "job_failed", "I could not complete the request."
                )
            if detached:
                if not self.may_save(kind):
                    return
                self.store.put(
                    self.user_id,
                    "inbox",
                    key,
                    {
                        "type": kind,
                        "text": text[:3500],
                        "status": status,
                        "sent_at": time.time(),
                        "sources": getattr(text, "sources", []),
                    },
                )
            if not self._closed:
                speech = re.sub(r"\[([^\]]*)\]\(https?://[^)]+\)", r"\1", text)
                speech = re.sub(r"https?://\S+|\[\d+\]", "", speech).strip()
                if speech:
                    self._results.put(speech[:850], turn)

        def finished(task):
            self._running.discard(task)
            if self.jobs is not None:
                self.jobs.pop(task, None)
            if not task.cancelled() and task.exception() is not None:
                # The owner or storage can disappear while a provider is running.
                import logging

                logging.getLogger(__name__).warning(
                    "Delivery failed (%s)", type(task.exception()).__name__
                )

        task = asyncio.create_task(run())
        if self.jobs is not None:
            self.jobs[task] = (self.user_id, self.device_id, kind)
        if not detached:
            self._running.add(task)
        task.add_done_callback(finished)
        return {"ok": True, "status": "started"}

    def drain(self):
        """The gateway calls this only after playback has finished."""
        return self._results.drain(self.turn)

    async def aclose(self):
        self._closed = True
        running = list(self._running)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        self.drain()
