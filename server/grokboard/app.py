"""Starlette application. One event loop owns the store and all active devices."""

import asyncio
import logging
import os
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles

from . import voices
from .accounts import Store
from .config import Config
from .device import disconnect, ota, websocket
from .web import ROOT, api, home


async def health(request):
    s = request.app.state
    s.store.db.execute("SELECT 1").fetchone()
    return JSONResponse({"ok": True, "backend": s.config.backend, "sessions": len(s.online)})


async def housekeeping(state):
    from .background import telegram_sender, tick

    next_catalog = 0
    while True:
        try:
            with state.store.db:
                state.store.db.execute(
                    "DELETE FROM history WHERE ts<?", (time.time() - 90 * 86400,)
                )
                state.store.db.execute("DELETE FROM codes WHERE expires<=?", (time.time(),))
                state.store.db.execute(
                    "DELETE FROM chat_codes WHERE expires<=?", (time.time(),)
                )
                state.store.db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
            await tick(
                state.store,
                state.store.user_ids(),
                send=telegram_sender(state.config, state.store),
            )
            if state.config.backend == "live" and time.monotonic() >= next_catalog:
                next_catalog = time.monotonic() + 86400
                await asyncio.to_thread(voices.refresh, state.config)
        except Exception as exc:  # noqa: BLE001 - supervise independent scheduled jobs
            logging.getLogger(__name__).warning("Housekeeping failed (%s)", type(exc).__name__)
        await asyncio.sleep(30)


async def on_error(request, exc):
    if isinstance(exc, HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    if isinstance(exc, PermissionError):
        return JSONResponse({"error": "Access denied"}, status_code=403)
    return JSONResponse({"error": "Invalid or expired request"}, status_code=400)


def create_app(config=None, *, store=None):
    config = config or Config.from_env()

    skin_path = Path(os.environ.get("GB_SKIN_DIR") or ROOT / "static" / "skins")

    async def poster(request):
        name = request.path_params["name"]
        if name not in ("sky", "web2000", "web3010"):
            raise HTTPException(404)
        path = skin_path / (name + ".png")
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404)
        return FileResponse(
            path,
            media_type="image/png",
            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
        )

    @asynccontextmanager
    async def lifespan(app):
        state = app.state
        state.store = store or Store(
            config.db_path, master_key=config.master_key, key_dir=config.key_dir
        )
        state.online = {}
        state.jobs = {}
        state.demo_uid = None
        if config.demo:
            state.demo_uid = state.store.create_user("Demo", role="owner")
            demo = state.store.bind_device(
                state.demo_uid, state.store.issue_bind_code("demo-board")
            )
            state.store.set_settings(state.demo_uid, demo, {"name": "SpotPear 1.28"})
        worker = asyncio.create_task(housekeeping(state))
        try:
            yield
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            for device in list(state.online):
                await disconnect(state, device)
            jobs = list(state.jobs)
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            if store is None:
                state.store.close()

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/healthz", health),
            Route("/xiaozhi/ota/", ota, methods=["GET", "POST"]),
            Route("/xiaozhi/ota/activate", ota, methods=["POST"]),
            WebSocketRoute("/xiaozhi/v1/", websocket),
            Route("/", home),
            Route(
                "/api/v1/{path:path}", api, methods=["GET", "POST", "PUT", "PATCH", "DELETE"]
            ),
            Route("/static/skins/{name}.png", poster),
            Mount("/static", app=StaticFiles(directory=ROOT / "static"), name="static"),
        ],
        exception_handlers={
            HTTPException: on_error,
            PermissionError: on_error,
            ValueError: on_error,
            sqlite3.IntegrityError: on_error,
        },
    )
    app.state.config = config
    limits = {}

    def limit(request, kind, cap):
        now = time.monotonic()
        host = request.client.host if request.client else "unknown"
        key = (kind, host)
        start, count = limits.get(key, (now, 0))
        if now - start >= 60:
            start, count = now, 0
        if len(limits) > 4096:
            for k, (t, _) in list(limits.items()):
                if now - t >= 60:
                    limits.pop(k)
            if key not in limits and len(limits) > 4096:
                raise HTTPException(429, "Rate limit")
        if count >= cap:
            raise HTTPException(429, "Try again later")
        limits[key] = (start, count + 1)

    app.state.limit = limit
    return app
