"""Closes an idle realtime session to stop paying for silence."""

from __future__ import annotations


class IdleGuard:
    def __init__(self, timeout_s: float = 90.0):
        self.timeout_s = timeout_s
        self.last_activity = 0.0

    def touch(self, now: float) -> None:
        self.last_activity = now

    def should_close(self, now: float) -> bool:
        return now - self.last_activity >= self.timeout_s
