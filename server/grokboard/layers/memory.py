"""Small, bounded, per-owner memory. No remote request on the speech path."""

from __future__ import annotations

import re
import time

from ..emotions import detect_mood
from .context import language, localized

ALLOWED_KEYS = (
    "name",
    "city",
    "job",
    "interests",
    "goal",
    "likes",
    "family",
    "pet",
    "other",
)
_EXTRACT = {
    "name": r"my name is ([\w'-]+(?: [\w'-]+)?)",
    "city": r"i live in ([\w -]{2,45})",
    "likes": r"i like ([\w -]{2,60})",
}


def should_summarize(turn):
    return turn > 0 and turn % 5 == 0


def invalidate_memory(store, user_id):
    """Clear derived data and pending excerpts, never re-read chat history to rebuild it."""
    for key in store.items(user_id, "memory"):
        store.remove(user_id, "memory", key)


def import_facts(store, user_id, facts, *, apply=False):
    """Validate a parsed owner export, only filling missing fields when explicitly enabled."""
    if not isinstance(facts, dict):
        raise TypeError("Expected an object mapping keys to text")
    existing = store.facts(user_id)
    accepted = {
        k: v.strip()
        for k, v in facts.items()
        if k in ALLOWED_KEYS
        and isinstance(v, str)
        and 0 < len(v.strip()) <= 256
        and k not in existing
    }
    if apply and accepted:
        invalidate_memory(store, user_id)
        for key, value in accepted.items():
            store.remember(user_id, key, value)
    return list(accepted)


def record_topic(store, uid, settings, text, *, now=None):
    """Incrementally update the last six user topics, only in encrypted storage."""
    state = store.items(uid, "memory")
    count = state.get("turns", 0) + 1
    now = time.time() if now is None else now
    recent = [item for item in state.get("recent", []) if now - item["ts"] <= 7 * 86400]
    recent.append({"text": text.strip()[:160], "ts": now})
    topics = [row["text"] for row in recent[-6:]]
    store.put(uid, "memory", "recent", recent[-12:])
    store.put(uid, "memory", "topics", topics)
    store.put(uid, "memory", "turns", count)
    if should_summarize(count):
        summary = " / ".join(dict.fromkeys(t[:110] for t in topics[-5:]))
        store.put(uid, "memory", "summary", summary)
        store.put(uid, "memory", "summary_time", now)
    mood = detect_mood(text, language(settings).split("-")[0])
    hint = {
        "anger": "calm",
        "sadness": "gentle",
        "anxiety": "reassuring",
        "joy": "upbeat",
        "interest": "curious",
    }.get(mood, "neutral")
    store.put(uid, "memory", "tone", hint)
    if count % 6 == 0:
        patterns = localized(settings).get("facts", _EXTRACT)
        for phrase in reversed(topics):
            for key, pattern in patterns.items():
                match = re.fullmatch(pattern, phrase.rstrip(".!"), re.IGNORECASE)
                if match and key in ALLOWED_KEYS and key not in store.facts(uid):
                    store.remember(uid, key, match.group(1).strip())
    if (
        settings.get("observer") is True
        and count >= 8
        and count % 4 == 0
        and count - state.get("last_offer", -5) >= 5
        and state.get("tone") == hint == "curious"
        and store.items(uid, "notes")
    ):
        store.put(uid, "memory", "last_offer", count)
        return localized(settings).get("offer", "I can also help organize your notes.")
    return None
