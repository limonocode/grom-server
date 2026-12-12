"""One asyncio process owns the encrypted reminder outbox and tool result queues."""

import asyncio
import http.client
import time
from collections import deque
from enum import StrEnum

from .providers import from_environment, telegram_sender

__all__ = ["Policy", "ResultQueue", "from_environment", "telegram_sender", "tick"]


class Policy(StrEnum):
    INTERRUPT = "INTERRUPT"
    WHEN_IDLE = "WHEN_IDLE"
    SILENT = "SILENT"


class ResultQueue:
    """Bounded, one per conversation. Idle delivery must wait for actual playback."""

    def __init__(self):
        self.ready = asyncio.Event()
        self.pending = deque(maxlen=32)

    def put(self, text, turn, policy=Policy.WHEN_IDLE, ttl=10):
        policy = Policy(policy)
        if policy == Policy.SILENT:
            return
        self.pending.append((turn + ttl, policy, text))
        self.ready.set()

    def drain(self, turn, *, idle=True):
        result = []
        for _ in range(len(self.pending)):
            expiry, policy, text = self.pending.popleft()
            if expiry < turn:
                continue
            if idle or policy == Policy.INTERRUPT:
                result.append(text)
            else:
                self.pending.append((expiry, policy, text))
        if not self.pending:
            self.ready.clear()
        return result


async def tick(store, user_ids, *, now=None, send=None):
    """Claim before awaiting external I/O. Never automatically replay uncertain sends."""
    now = time.time() if now is None else now
    sent = 0
    for uid in user_ids:
        reminders = store.items(uid, "reminders")
        for key in reminders:
            # Refresh after external I/O, when another tick could have claimed the next item.
            item = reminders.get(key)
            if (
                not item
                or item.get("status", "pending") != "pending"
                or item["due_at"] > now
            ):
                continue
            if item["channel"] == "inbox":
                store.put(
                    uid, "inbox", key, {**item, "sent_at": now, "status": "delivered"}
                )
            else:
                if send is None:
                    continue
                store.put(uid, "reminders", key, {**item, "status": "delivering"})
                try:
                    async with asyncio.timeout(10):
                        delivered = await send(uid, item)
                except (OSError, ValueError, http.client.HTTPException):
                    delivered = False
                # A reminder or its owner may have been deleted in flight.
                reminders = store.items(uid, "reminders")
                if key not in reminders:
                    continue
                if not delivered:
                    store.put(uid, "reminders", key, {**item, "status": "unconfirmed"})
                    continue
            store.put(uid, "reminders", key, {**item, "status": "sent", "sent_at": now})
            sent += 1
    return sent
