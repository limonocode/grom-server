"""Opt-in service adapters. The offline backend never obtains a network-capable tool."""

import asyncio
import base64
import http.client
import json
import os
import re
from functools import partial

import httpx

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


async def reason(question, *, key, model, search=None, transport=None):
    body = {"model": model, "input": question, "store": False}
    if search:
        body["tools"] = [{"type": search}]
    async with httpx.AsyncClient(transport=transport, timeout=20) as client:
        reply = await client.post(
            "https://api.x.ai/v1/responses",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
        )
        lines = [
            p["text"]
            for item in reply.raise_for_status().json()["output"]
            if item.get("type") == "message"
            for p in item["content"]
            if p["type"] == "output_text"
        ]
    if not lines:
        raise ValueError("Missing answer")
    return " ".join(lines)[:3500]


def document(artifact):
    kind, text = artifact["type"], artifact["text"]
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
        return (
            response.status == 200
            and json.loads(response.read(65536)).get("ok") is True
        )
    finally:
        conn.close()


async def _telegram(chat_id, text, *, token):
    return await asyncio.to_thread(_send_telegram, token, chat_id, text)


def from_environment(config):
    enabled = {k.strip() for k in os.getenv("GB_ENABLE_TOOLS", "").split(",")}
    result = streams(enabled, network=config.backend == "live")
    if config.backend != "live":
        return result
    if "weather" in enabled:
        result["get_weather"] = weather
    if "telegram" in enabled and os.getenv("TELEGRAM_BOT_TOKEN"):
        result["telegram_send"] = partial(
            _telegram, token=os.environ["TELEGRAM_BOT_TOKEN"]
        )
        result["telegram_file"] = result["telegram_send"]
    model = os.getenv("GB_REASONING_MODEL")
    if model:
        for tool in ("think_deep", "web_search", "x_search"):
            if tool in enabled:
                result[tool] = partial(
                    reason,
                    model=model,
                    key=config.xai_api_key,
                    search=None if tool == "think_deep" else tool,
                )
    if "make_image" in enabled and os.getenv("GB_IMAGE_MODEL"):
        result["make_image"] = partial(
            image, key=config.xai_api_key, model=os.environ["GB_IMAGE_MODEL"]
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
        return bool(chat.get("chat_id")) and await provider(
            chat["chat_id"], item["text"]
        )

    return send


async def image(prompt, *, key, model, transport=None):

    async with httpx.AsyncClient(transport=transport, timeout=22) as client:
        response = await client.post(
            "https://api.x.ai/v1/images/generations",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": model,
                "prompt": prompt,
                "n": 1,
                "response_format": "b64_json",
            },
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
    async with httpx.AsyncClient(
        transport=transport, timeout=3, trust_env=False
    ) as client:
        reply = await client.post(
            f"http://127.0.0.1:{port}/v1/{action}",
            headers={"Authorization": f"Bearer {key}"},
            json={"device_id": device_id, "preset": preset},
        )
        return reply.raise_for_status().json().get("ok") is True
