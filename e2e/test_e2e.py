"""HTTP and WS over actual loopback sockets. No credentials or external services."""

import asyncio
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import uvicorn
from websockets.exceptions import ConnectionClosed

from grokboard.app import create_app
from grokboard.config import Config

SERVER = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER / "tests"))
sys.path.insert(0, str(SERVER / "tools"))
from mock_xai import MockRealtimeServer
from virtual_board.vboard import Board


@asynccontextmanager
async def running(**overrides):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(sock.getsockname()[1])
        app = create_app(Config(public_url=url, demo=True, **overrides))
        server = uvicorn.Server(
            uvicorn.Config(app, access_log=False, log_level="error", ws="websockets-sansio")
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(8):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Server startup failed")
                    await asyncio.sleep(0.01)
            async with Board(url) as device:
                await device.pair()
                yield device
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


async def test_conversation_turn():
    provider = await MockRealtimeServer(binary=True, hold_done=True, frames=20).start()
    try:
        async with running(mock_url=provider.url) as board, board.talk():
            await board.speak("hello")

            def first():
                assert not provider.allow_done.is_set()
                provider.allow_done.set()

            out = await board.listen(first=first)
            assert provider.audio_bytes > 30000
            assert out["frames"] == 20 and out["samples"] == 28800 and out["emotion"]
            assert out["playback_ms"] >= 1000
            assert out["nonzero"]
    finally:
        await provider.stop()
    assert provider.connected == 0


async def test_barge_in():
    async with running() as board, board.talk():
        await board.speak("weather")
        interrupted = await board.listen(interrupt=True)
        assert 0 < interrupted["frames"] < 10
        await board.ping()
        await board.speak("stop")
        assert (await board.listen())["frames"] == 20


async def test_idle_ends_even_with_pings():
    async with running(idle_timeout_s=0.35) as board:
        async with board.talk():
            with pytest.raises(ConnectionClosed) as e:
                async with asyncio.timeout(2):
                    while True:
                        await board.ping()
                        await asyncio.sleep(0.04)
            assert e.value.rcvd.reason == "idle"
        assert (await board.http.get("/healthz")).json()["sessions"] == 0


async def test_disconnect_and_reconnect_existing_token():
    async with running(backend="echo") as board:
        async with board.talk():
            await board.speak("remember")
        for _ in range(50):
            if (await board.http.get("/healthz")).json()["sessions"] == 0:
                break
            await asyncio.sleep(0.02)
        async with board.talk():
            await board.speak("hello")
            assert (await board.listen())["nonzero"]


async def test_device_applies_or_rejects_wake_setting():
    async with running() as board:
        path = "/api/v1/devices/" + board.ident + "/settings"
        assert (
            await board.http.patch(path, json={"wake": {"mode": "preset", "preset": "hi_esp"}})
        ).is_success

        async def status():
            payload = (await board.http.get("/api/v1/devices")).json()
            return next(row["status"] for row in payload if row["id"] == board.ident)

        assert await status() == "pending"
        async with board.talk(reject_wake=True):
            assert board.settings["wake"]["model"] == "wn9_hiesp"
            assert await status() == "error"
        assert (await board.http.patch(path, json={"wake": {"mode": "touch_only"}})).is_success
        async with board.talk():
            assert board.settings["wake"] == {"mode": "touch_only"}
            assert await status() == "applied"
