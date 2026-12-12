"""Locale packs: command/intent patterns, emotion lexicon and UI strings.

The public repository ships English only (grokboard/locales/en.json). Other locales live in a
private overlay directory and are enabled with GB_LOCALE_DIR (path) and GB_LOCALE (code)."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

BUILTIN_DIR = Path(__file__).parent / "locales"
DEFAULT_LOCALE = "en"


def _search_dirs() -> list[Path]:
    dirs = []
    extra = os.environ.get("GB_LOCALE_DIR")
    if extra:
        dirs.append(Path(extra))
    dirs.append(BUILTIN_DIR)
    return dirs


@lru_cache(maxsize=16)
def load(code: str | None = None) -> dict:
    code = code or os.environ.get("GB_LOCALE", DEFAULT_LOCALE)
    for d in _search_dirs():
        p = d / f"{code}.json"
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    return json.loads((BUILTIN_DIR / f"{DEFAULT_LOCALE}.json").read_text(encoding="utf-8"))


def available() -> list[str]:
    codes = set()
    for d in _search_dirs():
        if d.exists():
            codes |= {p.stem for p in d.glob("*.json")}
    return sorted(codes)
