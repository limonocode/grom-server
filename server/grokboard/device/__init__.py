"""The legacy device checks OTA, polls /activate and repeats OTA after binding."""

import asyncio
import json
import os
import re
import time
from dataclasses import replace
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect

from .. import locale, wakeword
from ..layers import Hooks

SQUARE = "zhengchen-1.54tft-wifi"
ROUND = "sp-esp32-s3-1.28-box"
HARDWARE = (SQUARE, ROUND)
SKINS = ("sky", "web2000", "web3010")


def languages():
    return [
        code for code in locale.available() if re.fullmatch(r"[a-z]{2,3}(-[A-Z]{2})?", code)
    ]


def defaults(config, saved=None):
    """Use installed language packs, without erasing any unavailable preference."""
    settings = {
        "name": "My board",
        "language": os.getenv("GB_LOCALE", locale.DEFAULT_LOCALE),
        "persona": "default",
        "voice": config.voice,
        "skin": SKINS[0],
        "wake": wakeword.validate("preset", "ni_hao_xiaozhi"),
        "mode": "default",
        "pity": 0,
        "speed": 1.0,
        "reasoning": "none",
        "timezone_offset": 180,
        "memory": True,
        "observer": False,
        "extras": [],
    }
    if saved and saved.get("hardware") == SQUARE:
        settings["wake"] = wakeword.validate("preset", "local_phrase")
    settings.update(saved or {})
    if settings["language"] not in languages():
        settings["language"] = locale.DEFAULT_LOCALE
    return settings


def identity(conn):
    device = conn.headers.get("device-id", "").strip()
    client = conn.headers.get("client-id", "").strip()
    if not device or not client or max(len(client), len(device)) > 128:
        raise ValueError("Both device headers are required")
    return device, client


async def firmware_hints(request):
    """Treat the optional locale as a pairing hint. Preserve legacy OTA bodies."""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 16384:
            return {}
        body.extend(chunk)
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    language = data.get("language") if isinstance(data, dict) else None
    hints = {}
    if isinstance(language, str) and language in languages():
        hints["language"] = language
    board = data.get("board") if isinstance(data, dict) else None
    if isinstance(board, dict) and board.get("type") in HARDWARE:
        hints["hardware"] = board["type"]
    return hints


async def ota(request):
    # Starlette also routes HEAD to GET endpoints. A probe must never claim a token.
    if request.method in {"GET", "HEAD"}:
        return JSONResponse(
            {"ok": True, "protocol": "xiaozhi"}, headers={"Cache-Control": "no-store"}
        )
    s = request.app.state
    device, client = identity(request)
    hints = await firmware_hints(request)
    row = s.store.lookup(device, client)
    if row is None and s.store.user_for_device(device) is not None:
        raise HTTPException(403, "Device identity mismatch")
    if (
        hints
        and row is not None
        and row["token"] is None
        and row["claim_until"] > time.time()
    ):
        current = s.store.get_settings(row["uid"], row["id"])
        updates = {k: v for k, v in hints.items() if k not in current}
        if updates:
            s.store.set_settings(row["uid"], row["id"], updates)
    if request.url.path.endswith("activate"):
        return JSONResponse({"active": bool(row)}, status_code=200 if row else 202)
    offset = 180
    if row is None:
        s.limit(request, "activation", 120)
        code = s.store.issue_bind_code(device, client_id=client)
        answer = {
            "activation": {
                "code": code,
                "message": "Enter the code in your dashboard",
                "challenge": s.store.digest("challenge", device + client),
                "timeout_ms": 300000,
            }
        }
    else:
        offset = s.store.get_settings(row["uid"], row["id"]).get("timezone_offset", 180)
        origin = urlsplit(s.config.public_url)
        protocol = "wss" if origin.scheme == "https" else "ws"
        websocket = {"url": f"{protocol}://{origin.netloc}/xiaozhi/v1/", "version": 1}
        if row["token"] is None:
            token = s.store.claim(device, client)
            if not token:
                raise HTTPException(409, "Token claim expired. Remove and pair again.")
            websocket["token"] = token
        answer = {"websocket": websocket}
    answer["server_time"] = {"timestamp": int(time.time() * 1000), "timezone_offset": offset}
    return JSONResponse(answer, headers={"Cache-Control": "no-store"})


async def disconnect(state, device):
    current = state.online.pop(device, None)
    if current:
        ws, _, task = current
        try:
            await ws.close(code=4003)
        except (RuntimeError, OSError, WebSocketDisconnect):
            pass
        if task is not asyncio.current_task() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def websocket(ws):
    from ..background import from_environment
    from ..gateway import serve

    s = ws.app.state
    try:
        device, client = identity(ws)
        auth = ws.headers.get("authorization", "")
        if not auth.startswith("Bearer ") or ws.headers.get("protocol-version", "1") != "1":
            raise PermissionError
        uid, ident = s.store.authenticate(device, client, auth[7:])
    except (ValueError, PermissionError):
        await ws.close(code=4403)
        return
    if ident in s.online:
        await ws.close(code=4409)
        return
    config = s.config
    if config.backend == "live":
        override = os.getenv("XAI_API_KEY_" + ident.upper())
        if override:
            config = replace(config, xai_api_key=override)
    current = s.store.get_settings(uid, ident)
    reported = ws.headers.get("x-grom-board")
    # Old pairings can acquire a hardware profile after an authenticated reconnect.
    if reported in HARDWARE and "hardware" not in current:
        current = s.store.set_settings(uid, ident, {"hardware": reported})
    conf = defaults(config, current)
    hooks = Hooks(s.store, uid, ident, conf)
    hooks.jobs = s.jobs
    hooks.providers = from_environment(config, user_id=uid, device_id=ident, settings=conf)

    def ack(ok, error=""):
        latest = defaults(config, s.store.get_settings(uid, ident))
        if conf["wake"] != latest["wake"] or conf["skin"] != latest["skin"]:
            return
        with s.store.db:
            s.store.db.execute(
                "UPDATE devices SET status=? WHERE uid=? AND id=?",
                ("applied" if ok else "error", uid, ident),
            )

    def skin_changed(skin):
        current = defaults(config, s.store.get_settings(uid, ident))
        if skin not in SKINS or skin == conf["skin"] or current["skin"] != conf["skin"]:
            return
        state = s.store.lookup(device, client)["status"]
        s.store.set_settings(uid, ident, {"skin": skin})
        conf["skin"] = skin
        # A local change must not mark unrelated pending settings as acknowledged.
        if state != "pending":
            ack(state == "applied")

    hooks.settings_ack = ack
    hooks.skin_changed = skin_changed

    async def run():
        await ws.accept()
        with s.store.db:
            s.store.db.execute(
                "UPDATE devices SET last_seen=? WHERE uid=? AND id=?", (started, uid, ident)
            )
        return await serve(ws, config, conf, hooks)

    started = time.time()
    task = asyncio.create_task(run())
    s.online[ident] = (ws, hooks, task)
    reason = "disconnected"
    try:
        result = await task
        if isinstance(result, str) and result in {
            "idle",
            "aborted",
            "closed",
            "error",
            "disconnected",
            "timeout",
        }:
            reason = result
    except asyncio.CancelledError:
        reason = "revoked"
    finally:
        if ident in s.online and s.online[ident][2] is task:
            s.online.pop(ident)
        with s.store.db:
            s.store.db.execute(
                "INSERT INTO usage (uid,device,started,seconds,backend,reason,realtime_seconds) SELECT id,?,?,?,?,?,? FROM users WHERE id=?",
                (
                    ident,
                    started,
                    max(time.time() - started, 0),
                    config.backend,
                    reason,
                    getattr(hooks, "realtime_seconds", 0) if config.backend == "live" else 0,
                    uid,
                ),
            )
