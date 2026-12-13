"""Owner dashboard and same-origin JSON API."""

import asyncio
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response

from .. import locale, voices, wakeword
from ..background.agent import MEDIA, QUESTION_TOOLS
from ..background.providers import document, from_environment
from ..device import SKINS, SQUARE, defaults, disconnect, languages
from ..layers import EXTRA_TOOLS, invalidate_memory, persona_names

ROOT = Path(__file__).parent
UI_ERRORS = (
    "Invalid login",
    "Invalid or expired request",
    "Access denied",
    "Request too large",
    "JSON required",
    "JSON object required",
    "Sign in",
    "Busy",
    "Rate limit",
    "Try again later",
    "Board offline",
    "Telegram is not configured",
    "Unknown file",
    "Unknown endpoint",
    "Could not save your changes",
    "Connection failed",
)

env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=select_autoescape())
hasher = PasswordHasher()
HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
}


def reply(data):
    return JSONResponse(data, headers=HEADERS)


def samples(config):
    return voices.SampleCache(Path(config.samples_dir), None)


def settings(data, config):
    allowed = set(defaults(config))
    if not data or set(data) - allowed:
        raise ValueError
    for field in ("memory", "observer"):
        if field in data and not isinstance(data[field], bool):
            raise ValueError
    for field in ("voice", "persona", "name", "language", "reasoning"):
        if field in data and not isinstance(data[field], str):
            raise ValueError
    if "skin" in data and data["skin"] not in SKINS:
        raise ValueError
    if "name" in data and not 1 <= len(data["name"].strip()) <= 64:
        raise ValueError
    if "voice" in data:
        data["voice"] = voices.normalize(data["voice"])
        if data["voice"] not in voices.available(config.samples_dir):
            raise ValueError
    if "language" in data and data["language"] not in languages():
        raise ValueError
    if "persona" in data and data["persona"] not in persona_names():
        raise ValueError
    if "reasoning" in data and data["reasoning"] not in ("none", "high"):
        raise ValueError
    if "mode" in data and data["mode"] not in (
        "default",
        "adhd",
        "learn",
        "game",
        "calm",
    ):
        raise ValueError
    if "pity" in data and (type(data["pity"]) is not int or not -10 <= data["pity"] <= 10):
        raise ValueError
    if "speed" in data and (
        type(data["speed"]) not in (int, float) or not 0.7 <= data["speed"] <= 1.5
    ):
        raise ValueError
    if "timezone_offset" in data and (
        type(data["timezone_offset"]) != int or not -720 <= data["timezone_offset"] <= 840
    ):
        raise ValueError
    if "extras" in data and (
        not isinstance(data["extras"], list)
        or not all(i in EXTRA_TOOLS for i in data["extras"])
    ):
        raise ValueError
    if "wake" in data:
        w = data["wake"]
        if (
            not isinstance(w, dict)
            or not isinstance(w.get("mode"), str)
            or not isinstance(w.get("phrase", w.get("preset", "")), str)
        ):
            raise ValueError
        data["wake"] = wakeword.validate(w["mode"], w.get("phrase", w.get("preset")))
    return data


def cancel_jobs(s, uid, device=None, settings=None):
    """Cancel work on account removal, board revocation or withdrawn consent."""
    for task, (owner, board, kind) in list(s.jobs.items()):
        if uid != owner or (device is not None and device != board):
            continue
        if settings is None or settings.get("memory") is False or (
            kind in EXTRA_TOOLS and kind not in settings.get("extras", ())
        ):
            task.cancel()


def boards(s, uid):
    result = s.store.devices(uid)
    for row in result:
        row["settings"] = defaults(s.config, row["settings"])
        row["online"] = row["id"] in s.online
        providers = from_environment(s.config, user_id=uid, device_id=row["id"], settings=row["settings"])
        row["available"] = sorted(set(providers).intersection(QUESTION_TOOLS))
        row["media"] = sorted(set(providers).intersection(MEDIA))
    return result


async def home(request):
    s = request.app.state
    session = s.store.session(request.cookies.get("gb", ""))
    context = {}
    if session:
        uid = session["uid"]
        cache = samples(s.config)
        presets = voices.available(s.config.samples_dir)
        context = {
            "devices": boards(s, uid),
            "facts": s.store.facts(uid),
            "history": s.store.history(uid, 30),
            "usage": s.store.usage(uid),
            "telegram_ready": len(os.getenv("TELEGRAM_WEBHOOK_SECRET", "")) >= 16,
            "telegram_linked": "telegram" in s.store.items(uid, "links"),
            "notes": s.store.items(uid, "notes"),
            "inbox": s.store.items(uid, "inbox"),
            "reminders": s.store.items(uid, "reminders"),
            "artifacts": s.store.items(uid, "artifacts"),
            "personas": persona_names(),
            "extras": EXTRA_TOOLS,
            "media_names": MEDIA,
            "voices": [pair for pair in voices.CATALOG if pair[0] in presets],
            "samples": [v for v in voices.VOICE_IDS if cache.path_for(v).is_file()],
        }
    messages = {}
    path = os.getenv("GB_UI_TRANSLATIONS")
    if path:
        messages = json.loads(Path(path).read_text())
    page = env.get_template("home.html").render(
        **context,
        session=session,
        demo=s.config.demo,
        backend=s.config.backend,
        skins=dict(zip(SKINS, ("Clouds", "Web 2000", "Web 3010"), strict=True)),
        languages={
            code: messages.get(
                "language_" + code,
                "English" if code == locale.DEFAULT_LOCALE else code.upper(),
            )
            for code in languages()
        },
        errors={key: messages.get(key, key) for key in UI_ERRORS},
        translate=lambda key: messages.get(key, key),
        language=messages.get("lang", locale.DEFAULT_LOCALE),
    )
    return HTMLResponse(page, headers=HEADERS)


async def read_json(request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 16384:
            raise HTTPException(413, "Request too large")
        body.extend(chunk)
    if not body:
        return {}
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "JSON required")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise HTTPException(400, "JSON object required")
    return data


def field(data, name, min_size=1, max_size=256):
    value = data.get(name)
    if (
        not isinstance(value, str)
        or not min_size <= len(value.strip()) <= max_size
        or len(value) > max_size
    ):
        raise ValueError
    return value


async def authenticate(request, action, data):
    s = request.app.state
    s.limit(request, "password", 60 if s.config.demo else 15)
    if action == "demo":
        if (
            not s.config.demo
            or not s.demo_uid
            or request.headers.get("host") != urlsplit(s.config.public_url).netloc
        ):
            raise PermissionError
        uid = s.demo_uid
    else:
        name = field(data, "name", 1, 48).strip()
        password = field(data, "password", 12, 256)
        if action == "register":
            invitation = field(data, "invite")
            digest = await asyncio.to_thread(hasher.hash, password)
            uid = s.store.create_user(name, password=digest, invite=invitation)
        elif action == "login":
            user = s.store.db.execute(
                "SELECT id,password FROM users WHERE name=?", (name,)
            ).fetchone()
            if not user or not user["password"]:
                raise HTTPException(401, "Invalid login")
            try:
                await asyncio.to_thread(hasher.verify, user["password"], password)
            except VerificationError:
                raise HTTPException(401, "Invalid login") from None
            uid = user["id"]
        else:
            raise HTTPException(404)
    token, csrf = s.store.login(uid)
    result = reply({"csrf": csrf})
    result.set_cookie(
        "gb",
        token,
        httponly=True,
        secure=s.config.public_url.startswith("https:"),
        samesite="lax",
        max_age=43200,
    )
    return result


async def api(request):
    s = request.app.state
    store = s.store
    path = request.path_params["path"]
    method = request.method
    if method not in ("GET", "HEAD"):
        if (
            request.headers.get("origin", s.config.public_url) != s.config.public_url
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            raise PermissionError
        data = await read_json(request)
    else:
        data = {}
    if method == "POST" and path == "integrations/telegram/confirm":
        secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
        supplied = request.headers.get("x-telegram-bot-api-secret-token", "")
        if len(secret) < 16 or not hmac.compare_digest(secret.encode(), supplied.encode()):
            raise PermissionError
        msg = data.get("message")
        chat = msg.get("chat") if isinstance(msg, dict) else None
        if (
            not isinstance(chat, dict)
            or chat.get("type") != "private"
            or type(chat.get("id")) is not int
            or chat["id"] <= 0
        ):
            raise PermissionError
        match = re.fullmatch(r"/link ([a-zA-Z0-9_-]{22})", field(msg, "text"))
        if not match:
            raise PermissionError
        with store.db:
            row = store.db.execute(
                "DELETE FROM chat_codes WHERE digest=? AND expires>? RETURNING uid",
                (store.digest("telegram", match[1]), time.time()),
            ).fetchone()
            if not row:
                raise PermissionError
            store.put(row["uid"], "links", "telegram", {"chat_id": str(chat["id"])})
        return reply({"ok": True})
    if method == "POST" and path in ("auth/register", "auth/login", "auth/demo"):
        return await authenticate(request, path.split("/")[1], data)
    token = request.cookies.get("gb", "")
    session = store.session(token)
    if not session:
        raise HTTPException(401, "Sign in")
    uid = session["uid"]
    if method not in ("GET", "HEAD") and not hmac.compare_digest(
        session["csrf"], request.headers.get("x-csrf-token", "")
    ):
        raise PermissionError
    if path == "me" and method == "GET":
        return reply(dict(session))
    if path == "auth/logout" and method == "POST":
        with store.db:
            store.db.execute(
                "DELETE FROM sessions WHERE digest=?", (store.digest("session", token),)
            )
        response = reply({"ok": True})
        response.delete_cookie("gb")
        return response
    if path == "admin/invites" and method == "POST":
        if session["role"] not in ("owner", "admin"):
            raise PermissionError
        return reply({"invite": store.invite()})
    if path == "integrations/telegram/link":
        if method == "DELETE":
            with store.db:
                store.db.execute("DELETE FROM chat_codes WHERE uid=?", (uid,))
                store.remove(uid, "links", "telegram")
            return reply({"ok": True})
        if method == "POST":
            if len(os.getenv("TELEGRAM_WEBHOOK_SECRET", "")) < 16:
                raise HTTPException(409, "Telegram is not configured")
            code = secrets.token_urlsafe(16)
            with store.db:
                store.db.execute(
                    "INSERT OR REPLACE INTO chat_codes VALUES(?,?,?)",
                    (store.digest("telegram", code), uid, time.time() + 300),
                )
            return reply({"command": "/link " + code, "ttl": 300})
    if path == "devices/bind" and method == "POST":
        s.limit(request, "bind", 60 if s.config.demo else 12)
        code = field(data, "code", 6, 6)
        if not re.fullmatch("[0-9]{6}", code):
            raise ValueError
        return reply({"id": store.bind_device(uid, code)})
    if path == "devices" and method == "GET":
        return reply(boards(s, uid))
    match = re.fullmatch("devices/([a-f0-9]{64})(?:/(settings|say))?", path)
    if match:
        ident, action = match.groups()
        current = store.get_settings(uid, ident)
        if action == "settings":
            if method == "PATCH":
                changes = settings(data, s.config)
                wake = changes.get("wake")
                if (wake and wake["mode"] != "touch_only"
                    and (wake.get("preset") == "local_phrase") != (current.get("hardware") == SQUARE)):
                    raise ValueError("Wake mode not available on this board")
                current = store.set_settings(uid, ident, changes)
                if "memory" in changes or "extras" in changes:
                    cancel_jobs(s, uid, ident, current)
                if changes.get("memory") is False and ident in s.online:
                    await disconnect(s, ident)
            if method in ("PATCH", "GET"):
                return reply(defaults(s.config, current))
        if action == "say" and method == "POST":
            if ident not in s.online:
                raise HTTPException(409, "Board offline")
            queue = s.online[ident][1].say_queue
            if queue.full():
                raise HTTPException(429, "Busy")
            queue.put_nowait(field(data, "text", 1, 800))
            return reply({"queued": True})
        if not action and method == "DELETE":
            cancel_jobs(s, uid, ident)
            store.revoke(uid, ident)
            await disconnect(s, ident)
            return reply({"ok": True})
    if path == "memory/facts":
        if method == "GET":
            return reply(store.facts(uid))
        if method in ("PUT", "DELETE"):
            key = field(data, "key", 1, 64)
            if method == "PUT":
                store.remember(uid, key, field(data, "value", 1, 1024))
            else:
                store.forget(uid, key)
            invalidate_memory(store, uid)
            return reply(store.facts(uid))
    if path == "memory/history":
        if method == "GET":
            return reply(store.history(uid, 1000))
        if method == "DELETE":
            with store.db:
                store.db.execute("DELETE FROM history WHERE uid=?", (uid,))
            invalidate_memory(store, uid)
            return reply({"ok": True})
    artifact = re.fullmatch("artifacts/([a-f0-9]{32})", path)
    if artifact and method == "GET":
        item = store.items(uid, "artifacts").get(artifact[1])
        if not item:
            raise HTTPException(404, "Unknown file")
        name, body, mime = document(item)
        return Response(
            body,
            media_type=mime,
            headers={
                **HEADERS,
                "Content-Security-Policy": "sandbox; default-src 'none'",
                "Content-Disposition": f'attachment; filename="{name}"',
            },
        )
    if path in ("inbox", "notes", "reminders", "artifacts") and method == "GET":
        return reply(store.items(uid, path))
    if path == "usage" and method == "GET":
        return reply(store.usage(uid))
    if path == "voices" and method == "GET":
        return reply(
            [
                pair
                for pair in voices.CATALOG
                if pair[0] in voices.available(s.config.samples_dir)
            ]
        )
    if path == "wake/presets" and method == "GET":
        return reply(wakeword.PRESETS)
    match = re.fullmatch("voices/([a-z]+)/sample", path)
    if match and method == "GET":
        p = samples(s.config).path_for(match[1])
        if p.is_file():
            return FileResponse(p, media_type="audio/mpeg", headers=HEADERS)
    if path == "me/export" and method == "GET":
        response = reply(store.export(uid))
        response.headers["Content-Disposition"] = 'attachment; filename="grok-board.json"'
        return response
    if path == "me" and method == "DELETE":
        if data.get("confirm") != session["name"]:
            raise PermissionError
        # Cascade device credentials and user sessions before yielding to a reconnect.
        active = [ident for ident, (_, hooks, _) in s.online.items() if hooks.user_id == uid]
        cancel_jobs(s, uid)
        store.delete_user_data(uid)
        for ident in active:
            current = s.online.get(ident)
            if current and current[1].user_id == uid:
                await disconnect(s, ident)
        response = reply({"ok": True})
        response.delete_cookie("gb")
        return response
    raise HTTPException(404, "Unknown endpoint")
