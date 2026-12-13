"""Opt-in service adapters. The offline backend never obtains a network-capable tool."""

import asyncio
import base64
import http.client
import json
import os
import re
from functools import partial

import httpx

from . import agent
from .agent import respond as reason
from .audio import streams


async def weather(city, *, transport=None):
    async with httpx.AsyncClient(transport=transport, timeout=3) as client:
        geo = await client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1},
        )
        matches = geo.raise_for_status().json().get("results", [])
        if not matches:
            raise ValueError("City not found")
        location = matches[0]
        report = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": location["latitude"],
                "longitude": location["longitude"],
                "current": "temperature_2m,weather_code",
                "timezone": "auto",
                "daily": "temperature_2m_max,temperature_2m_min,weather_code",
                "forecast_days": 2,
            },
        )
        data = report.raise_for_status().json()
        return {
            "city": location["name"],
            "temp_c": data["current"]["temperature_2m"],
            "condition": data["current"]["weather_code"],
            "daily": data.get("daily"),
            "source": "Open-Meteo",
        }


def document(artifact):
    kind, text = artifact["type"], artifact["text"]
    if kind == "speech":
        return "speech.mp3", base64.b64decode(text, validate=True), "audio/mpeg"
    if kind == "video" and agent.checked_url(text):
        return "video.url", (text + "\r\n").encode(), "text/uri-list"
    if kind == "image":
        header, _, data = text.partition(",")
        filetypes = {
            "data:image/jpeg;base64": ("jpg", "image/jpeg"),
            "data:image/png;base64": ("png", "image/png"),
        }
        ext, mime = filetypes[header]
        return "image." + ext, base64.b64decode(data, validate=True), mime
    if kind not in {"table", "diagram", "news", "find_media", "review_week"}:
        raise ValueError("Unsupported document type")
    ext, mime = {"table": ("csv", "text/csv"), "diagram": ("svg", "image/svg+xml")}.get(
        kind, ("txt", "text/plain")
    )
    return f"{kind}.{ext}", text.encode("utf-8"), mime


def _send_telegram(token, chat_id, text):
    # The Bot API has a credential in its path. Keep it out of HTTP client request logs.
    if not re.fullmatch(r"[1-9][0-9]{0,19}", str(chat_id)):
        return False
    if isinstance(text, dict):
        method = "sendDocument"
        req = httpx.Request(
            "POST",
            "https://api.telegram.org",
            data={"chat_id": chat_id},
            files={"document": document(text)},
        )
        content, kind = req.read(), req.headers["content-type"]
    else:
        method = "sendMessage"
        content, kind = (
            json.dumps({"chat_id": chat_id, "text": text}),
            "application/json",
        )
    conn = http.client.HTTPSConnection("api.telegram.org", timeout=5)
    try:
        conn.request(
            "POST",
            f"/bot{token}/{method}",
            content,
            {"Content-Type": kind},
        )
        response = conn.getresponse()
        return response.status == 200 and json.loads(response.read(65536)).get("ok") is True
    finally:
        conn.close()


async def _telegram(chat_id, text, *, token):
    return await asyncio.to_thread(_send_telegram, token, chat_id, text)


def _references(user_id, device_id):
    # A new owner of the same hardware must not inherit the previous owner's library.
    if not user_id or not device_id:
        return {}
    try:
        row = json.loads(os.getenv("GB_REFERENCES") or "{}")[f"{user_id}/{device_id}"]
        return row if isinstance(row, dict) else {}
    except (ValueError, KeyError, TypeError):
        return {}


def from_environment(config, *, user_id=None, device_id=None, settings=None):
    enabled = {k.strip() for k in os.getenv("GB_ENABLE_TOOLS", "").split(",")}
    result = streams(enabled, network=config.backend == "live")
    if config.backend != "live":
        return result
    if "weather" in enabled:
        result["get_weather"] = weather
    if "telegram" in enabled and os.getenv("TELEGRAM_BOT_TOKEN"):
        result["telegram_send"] = partial(_telegram, token=os.environ["TELEGRAM_BOT_TOKEN"])
        result["telegram_file"] = result["telegram_send"]
    if "xai" in enabled:
        enabled.update(set(agent.QUESTION_TOOLS) - {"search_mcp"})
        enabled.update(agent.MEDIA)
    refs = _references(user_id, device_id)
    settings = settings or {}
    key = config.xai_api_key
    model = os.getenv("GB_REASONING_MODEL", "").strip() or "grok-4.3"
    for name in enabled.intersection(agent.QUESTION_TOOLS):
        kwargs = {}
        if name == "search_files":
            collection = refs.get("collection")
            if not isinstance(collection, str) or not re.fullmatch(
                r"[a-zA-Z0-9_-]{1,160}", collection
            ):
                continue
            kwargs["collection"] = collection
        elif name == "search_mcp":
            if not (mcp := agent.reference_settings(refs)):
                continue
            kwargs["mcp"] = mcp
        result[name] = partial(
            reason, model=model, key=key, search=agent.TOOL_KIND.get(name), **kwargs
        )
    for name in enabled.intersection(agent.MEDIA):
        if name in ("make_image", "edit_image"):
            result[name] = partial(
                image, key=key, model=os.getenv("GB_IMAGE_MODEL") or "grok-imagine-image"
            )
        elif name == "describe_image":
            result[name] = partial(reason, key=key, model=model)
        elif name in ("make_video", "animate_image"):
            result[name] = partial(
                agent.video, key=key, model=os.getenv("GB_VIDEO_MODEL") or "grok-imagine-video"
            )
        elif name == "narrate":
            result[name] = partial(
                agent.narrate,
                key=key,
                voice=settings.get("voice", config.voice),
                language=settings.get("language", "en").split("-")[0],
            )
    if os.getenv("GB_MEDIA_KEY") and os.getenv("GB_MEDIA_PORT", "").isdigit():
        port = int(os.environ["GB_MEDIA_PORT"])
        if 1 <= port <= 65535:
            for name in ("ambient", "radio", "projector"):
                if name in enabled:
                    result[name] = partial(
                        media, action=name, port=port, key=os.environ["GB_MEDIA_KEY"]
                    )
    return result


def telegram_sender(config, store):
    provider = from_environment(config).get("telegram_send")
    if not provider:
        return None

    async def send(user_id, item):
        chat = store.items(user_id, "links").get("telegram", {})
        return bool(chat.get("chat_id")) and await provider(chat["chat_id"], item["text"])

    return send


async def image(prompt, *, key, model, transport=None, image=None):
    body = {"model": model, "prompt": prompt, "n": 1, "response_format": "b64_json"}
    endpoint = "generations"
    if image:
        endpoint = "edits"
        body["image"] = {"url": image, "type": "image_url"}
    async with httpx.AsyncClient(transport=transport, timeout=70) as client:
        response = await client.post(
            f"{agent.API}/images/{endpoint}",
            headers={"Authorization": f"Bearer {key}"},
            json=body,
        )
        encoded = response.raise_for_status().json()["data"][0]["b64_json"]
    if len(encoded) > 8_000_000:
        raise ValueError("Image too large")
    raw = base64.b64decode(encoded, validate=True)
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "data:image/png;base64," + encoded
    if raw.startswith(b"\xff\xd8\xff"):
        return "data:image/jpeg;base64," + encoded
    raise ValueError("Unsupported image format")


async def media(*, device_id, preset, action, port, key, transport=None):
    # The server administrator supplies the fixed local adapter. Never proxy a model URL.
    async with httpx.AsyncClient(transport=transport, timeout=3, trust_env=False) as client:
        reply = await client.post(
            f"http://127.0.0.1:{port}/v1/{action}",
            headers={"Authorization": f"Bearer {key}"},
            json={"device_id": device_id, "preset": preset},
        )
        return reply.raise_for_status().json().get("ok") is True
