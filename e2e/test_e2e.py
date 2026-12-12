"""HTTP and WS over actual loopback sockets. No credentials or external services."""

import asyncio
import json
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import uvicorn
import websockets
from websockets.exceptions import ConnectionClosed

from grokboard.app import create_app
from grokboard.config import Config
from grokboard.gateway.opus import Encoder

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
        path = "/api/v1/devices/" + board.ident + "/settings"
        desired = {"skin": "web2000", "wake": {"mode": "touch_only"}}
        assert (await board.http.patch(path, json=desired)).is_success
        async with board.talk(captions=True):
            await board.speak("remember")
        for _ in range(50):
            if (await board.http.get("/healthz")).json()["sessions"] == 0:
                break
            await asyncio.sleep(0.02)
        assert (await board.http.get("/xiaozhi/ota/")).json()["ok"]
        keys = ("Device-Id", "Client-Id")
        status = await board.http.post(
            "/xiaozhi/ota/", headers={k: board.headers[k] for k in keys}, json={}
        )
        assert status.json()["websocket"] == {"url": board.wsurl, "version": 1}
        async with board.talk(captions=True):
            assert all(board.settings[k] == v for k, v in desired.items())
            assert "volume" not in board.settings
            await board.speak("hello")
            assert (await board.listen())["nonzero"]


@asynccontextmanager
async def pending_volume_change(volume):
    """Firmware resumes listening immediately after each tts.stop, before the MCP ack."""
    speaker = "self.audio_speaker.set_volume"
    args = {"volume": volume}
    provider = await MockRealtimeServer(
        binary=True, frames=2, tool_call={"name": "set_volume", "arguments": args}
    ).start()
    try:
        async with (
            running(mock_url=provider.url) as board,
            websockets.connect(
                board.wsurl, additional_headers=board.headers, proxy=None
            ) as ws,
        ):
            board.socket = ws

            async def rpc(method, **reply):
                request = await board.read()
                assert request["type"] == "mcp"
                payload = request["payload"]
                assert payload["method"] == method
                await board.send(
                    "mcp", payload={"jsonrpc": "2.0", "id": payload["id"], **reply}
                )
                return payload["params"]

            await board.send("hello", features={"mcp": True, "captions": True})
            assert (await board.read())["type"] == "hello"
            await board.send("listen", state="start", mode="realtime")
            await rpc("initialize", result={"capabilities": {"tools": {}}})
            await rpc("tools/list", result={"tools": [{"name": speaker}]})
            with Encoder(16000) as enc:
                await ws.send(enc.encode(b"\x00\x10" * 960))
            board.end = time.monotonic()
            assert (await board.listen())["frames"] == 2
            await board.send("listen", state="start", mode="realtime")
            request = await board.read()
            assert request["type"] == "mcp"
            payload = request["payload"]
            assert payload["method"] == "tools/call"
            assert payload["params"] == {"name": speaker, "arguments": args}
            yield board, provider, {"jsonrpc": "2.0", "id": payload["id"]}
    finally:
        await provider.stop()


@pytest.mark.parametrize("volume,applied", [(0, True), (35, True), (100, True), (35, False)])
async def test_volume_survives_realtime_listen_after_spoken_preamble(volume, applied):
    async with pending_volume_change(volume) as (board, provider, reply):
        if applied:
            reply["result"] = {"content": [{"type": "text", "text": "ok"}]}
        else:
            reply["error"] = {"code": -32603, "message": "Speaker level not confirmed"}
        await board.send("mcp", payload=reply)
        assert (await board.listen())["frames"] == 2
        outputs = [
            ev["item"]["output"]
            for ev in provider.received
            if ev["type"] == "conversation.item.create"
            and ev["item"]["type"] == "function_call_output"
        ]
        assert len(outputs) == 1
        assert json.loads(outputs[0])["ok"] is applied
        await board.send("listen", state="start", mode="realtime")
        await board.ping()
        assert len(provider.paths) == 1


async def test_explicit_abort_drops_late_volume_acknowledgement():
    async with pending_volume_change(35) as (board, provider, reply):
        await board.send("abort", reason="user")
        await board.send("listen", state="start", mode="realtime")
        reply["result"] = {"content": [{"type": "text", "text": "ok"}]}
        await board.send("mcp", payload=reply)
        await board.ping()
        events = [ev["type"] for ev in provider.received]
        assert "response.cancel" in events
        assert "conversation.item.create" not in events
        assert "response.create" not in events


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
