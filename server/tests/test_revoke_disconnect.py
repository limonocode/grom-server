"""Revoke a board after its transport closed, while the voice task is still online."""

import asyncio

import httpx
import pytest
from starlette.websockets import WebSocket

from grokboard.app import create_app
from grokboard.config import Config


async def test_revoke_after_peer_disconnect():
    config = Config()
    app = create_app(config)
    closed = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        if message["type"] == "websocket.close":
            closed.append(message["code"])
            # Starlette translates a transport OSError into WebSocketDisconnect(1006).
            raise BrokenPipeError("Peer has already closed the connection")

    async with app.router.lifespan_context(app):
        store = app.state.store
        uid = store.create_user("test")
        session, csrf = store.login(uid)
        code = store.issue_bind_code("board", client_id="another-client")
        ident = store.bind_device(uid, code)
        ticket = store.claim("board", "another-client")
        assert store.authenticate("board", "another-client", ticket) == (uid, ident)
        ws = WebSocket({"type": "websocket"}, receive, send)
        await ws.accept()
        task = asyncio.create_task(asyncio.Event().wait())
        app.state.online[ident] = (ws, None, task)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url=config.public_url,
                cookies={"gb": session},
                headers={"Origin": config.public_url, "X-CSRF-Token": csrf},
            ) as client:
                reply = await client.delete(f"/api/v1/devices/{ident}")
            assert reply.status_code == 200 and reply.json() == {"ok": True}
            assert closed == [4003]
            assert ident not in app.state.online and task.cancelled()
            with pytest.raises(PermissionError):
                store.authenticate("board", "another-client", ticket)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
