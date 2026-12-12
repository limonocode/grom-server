"""Emotion layer. Lexicon fallback from the locale pack (no model call); a Grok fast model can override it.

7 moods are mapped to the 21 emotion names the board can render."""

from __future__ import annotations

import re

from . import locale

MOODS = ("joy", "calm", "anger", "sadness", "interest", "anxiety", "neutral")

BOARD_EMOTIONS = (
    "neutral",
    "happy",
    "laughing",
    "funny",
    "sad",
    "angry",
    "crying",
    "loving",
    "embarrassed",
    "surprised",
    "shocked",
    "thinking",
    "winking",
    "cool",
    "relaxed",
    "delicious",
    "kissy",
    "confident",
    "sleepy",
    "silly",
    "confused",
)

MOOD_TO_FACE = {
    "joy": "happy",
    "calm": "relaxed",
    "anger": "angry",
    "sadness": "sad",
    "interest": "thinking",
    "anxiety": "confused",
    "neutral": "neutral",
}


def detect_mood(text: str, locale_code: str | None = None) -> str:
    lexicon = locale.load(locale_code)["emotion_lexicon"]
    t = text.lower()
    best, best_score = "neutral", 0
    for mood, words in lexicon.items():
        score = sum(len(re.findall(re.escape(w), t)) for w in words)
        if score > best_score:
            best, best_score = mood, score
    return best


def face_for(mood: str) -> str:
    return MOOD_TO_FACE.get(mood, "neutral")


# Prefer the first grapheme. Do not block playback while waiting for a transcript.
_FACES = {
    "😐": "neutral",
    "🙂": "happy",
    "😊": "happy",
    "😄": "happy",
    "😂": "laughing",
    "🤣": "funny",
    "😔": "sad",
    "😢": "crying",
    "😠": "angry",
    "😍": "loving",
    "😳": "embarrassed",
    "😮": "surprised",
    "😱": "shocked",
    "🤔": "thinking",
    "😉": "winking",
    "😎": "cool",
    "😌": "relaxed",
    "😋": "delicious",
    "😘": "kissy",
    "😏": "confident",
    "😴": "sleepy",
    "🤪": "silly",
    "😕": "confused",
}


def emotion_from_text(text: str, language: str = "en") -> str:
    sample = text.lstrip()[:512]
    return _FACES.get(sample[:1]) or face_for(detect_mood(sample, language))
