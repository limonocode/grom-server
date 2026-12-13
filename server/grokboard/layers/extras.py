"""Opt-in extensions. Never accept device IDs, chat IDs, shell commands or arbitrary URLs."""

import csv
import html
import io
import time
from uuid import uuid4

from ..background.agent import IMAGE_INPUT, MEDIA
from ..background.audio import playable

EXTRA_TOOLS = (
    "make_table",
    "make_diagram",
    *MEDIA,
    "review_week",
    "news",
    "find_media",
    "ambient",
    "radio",
    "projector",
)
PRESETS = {
    "ambient": ["rain", "stream", "stop"],
    "radio": ["groove", "drone", "stop"],
    "projector": ["mute", "volume_up", "volume_down", "pause", "play"],
}


def schemas(hooks, function, text):
    allowed = set(hooks.settings.get("extras", ()))
    for name in EXTRA_TOOLS:
        if name not in allowed:
            continue
        if name in PRESETS:
            sources = hooks.providers.get(name + "_streams") if hooks.media_call else None
            if sources or name in hooks.providers:
                options = [*sources, "stop"] if sources else PRESETS[name]
                yield function(
                    name,
                    f"Control {name} via an approved preset.",
                    preset={"type": "string", "enum": options},
                )
        elif hooks.memory_enabled:
            if name == "make_table":
                yield function(
                    name,
                    "Save a table. Provide CSV rows including a header.",
                    rows=text,
                )
            elif name == "make_diagram":
                yield function(
                    name, "Save a flow diagram. Separate steps with ->.", steps=text
                )
            elif name == "review_week":
                yield function(name, "Save a digest of this week's recent topics.")
            elif name in MEDIA and name in hooks.providers:
                yield function(
                    name, MEDIA[name][1] + " Only on explicit request.", prompt=text
                )
            elif name in ("news", "find_media") and "web_search" in hooks.providers:
                description = (
                    "Gather recent news for this topic."
                    if name == "news"
                    else "Find a short selection of media recommendations with sources."
                )
                yield function(name, description, topic=text)


def _diagram(steps):
    labels = [s.strip() for s in steps.split("->")]
    if not 2 <= len(labels) <= 14 or not all(0 < len(s) <= 60 for s in labels):
        raise ValueError("Provide 2 to 14 short steps")
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="{len(labels) * 80}">']
    for i, label in enumerate(labels):
        y = 80 * i + 10
        if i:
            svg.append(
                f'<path d="M320 {y - 24}v22l-5 -6m5 6l5 -6" stroke="#248164" fill="none"/>'
            )
        svg.append(f'<rect x="10" y="{y}" width="620" height="56" rx="8" fill="#143833"/>')
        svg.append(
            f'<text x="320" y="{y + 33}" text-anchor="middle" fill="white" '
            f'font-family="monospace" font-size="16">{html.escape(label)}</text>'
        )
    return "".join(svg) + "</svg>"


def _table(rows):
    data = list(csv.reader(io.StringIO(rows), strict=True))
    if (
        len(data) < 2
        or not 1 <= len(data[0]) <= 20
        or any(len(row) != len(data[0]) for row in data)
    ):
        raise ValueError("Rows must match the header")
    output = io.StringIO()
    writer = csv.writer(output)
    for row in data:
        writer.writerow(
            [
                "'" + cell if cell.lstrip().startswith(("=", "+", "-", "@")) else cell
                for cell in row
            ]
        )
    return output.getvalue()


async def dispatch(hooks, name, args):
    store, uid = hooks.store, hooks.user_id

    def save(kind, text):
        if not hooks.may_save(name):
            raise PermissionError("Extension unavailable")
        key = uuid4().hex
        store.put(
            uid,
            "artifacts",
            key,
            {"type": kind, "text": text, "created_at": time.time()},
        )
        return {"ok": True, "id": key}

    if name in PRESETS:
        sources = hooks.providers.get(name + "_streams") if hooks.media_call else None
        if sources:
            preset = args["preset"]
            stream = None if preset == "stop" else playable(hooks, sources[preset])
            accepted = await hooks.media_call(stream)
            if not accepted:
                if stream is not None:
                    await stream.aclose()
                return {"ok": False, "error": "Playback unavailable"}
            return {"ok": True, "status": "stopped" if stream is None else "queued"}
        ok = await hooks.providers[name](device_id=hooks.device_id, preset=args["preset"])
        return {"ok": ok is True}
    if name == "make_table":
        return save("table", _table(args["rows"]))
    if name == "make_diagram":
        return save("diagram", _diagram(args["steps"]))
    if name == "review_week":
        turns = store.items(uid, "memory").get("recent", [])
        recent = list(
            dict.fromkeys(row["text"] for row in turns if row["ts"] > time.time() - 7 * 86400)
        )[-12:]
        if not recent:
            return {"ok": False, "error": "No recent conversations"}
        return save("review_week", "\n".join(f"- {topic}" for topic in recent))
    if name in ("news", "find_media"):

        async def collect():
            instruction = (
                "Summarize recent news with sources on "
                if name == "news"
                else "Recommend a few media titles with links to official sources about "
            )
            digest = await hooks.providers["web_search"](instruction + args["topic"])
            save(name, digest)
            return digest

        return hooks.start(collect, kind=name)
    if name in MEDIA:
        from .context import localized

        kwargs = {}
        if name in IMAGE_INPUT:
            images = (
                a for a in store.items(uid, "artifacts").values() if a.get("type") == "image"
            )
            latest = max(images, key=lambda a: a["created_at"], default=None)
            if not latest or not latest["text"].startswith(
                ("data:image/png;base64,", "data:image/jpeg;base64,")
            ):
                return {"ok": False, "error": "Generate an image in this account first"}
            kwargs["image"] = latest["text"]

        kind = MEDIA[name][0]

        async def generate():
            data = await hooks.providers[name](args["prompt"], **kwargs)
            if not kind:
                return data
            save(kind, data)
            return localized(hooks.settings).get(
                "file_ready", "Your file is available in your account."
            )

        return hooks.start(generate, kind=name, timeout=220 if kind == "video" else 85)
    raise ValueError("Unknown extension")
