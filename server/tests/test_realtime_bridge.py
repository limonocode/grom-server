from mock_xai import MockRealtimeServer

from grokboard.realtime import RealtimeBridge


async def test_session_update_sets_voice_carina(mock_xai):
    async with RealtimeBridge(mock_xai.url, api_key="", voice="carina") as rt:
        await rt.send_audio(b"\x00\x00" * 1600)
        await rt.commit()
        out = await rt.collect_response()
    first = mock_xai.received[0]
    assert first["type"] == "session.update"
    assert first["session"]["voice"] == "carina"
    assert first["session"]["turn_detection"]["type"] == "server_vad"
    assert "Hello" in out["transcript"]
    assert len(out["audio"]) == 4800


async def test_tool_call_is_surfaced():
    server = MockRealtimeServer(
        tool_call={"name": "get_weather", "arguments": {"city": "Paris"}}
    )
    await server.start()
    try:
        async with RealtimeBridge(server.url, api_key="") as rt:
            await rt.commit()
            out = await rt.collect_response()
        assert out["tool_calls"] == [
            {"name": "get_weather", "arguments": {"city": "Paris"}}
        ]
    finally:
        await server.stop()


async def test_loopback_only_and_no_credentials_in_mocks():
    import pytest

    for url, key, live in (
        ("wss://api.x.ai/v1/realtime", "never-send", False),
        ("ws://example.org", "", False),
        ("ws://127.0.0.1:8000", "never-send", False),
        ("ws://api.x.ai/v1/realtime", "never-send", True),
        ("wss://example.org/", "never-send", True),
        ("wss://api.x.ai/v1/realtime", "", True),
    ):
        with pytest.raises(ValueError):
            async with RealtimeBridge(url, key, live=live):
                raise AssertionError("request must be refused")


async def test_streaming_audio_arrives_before_done_and_keeps_packet_boundaries():
    import asyncio

    from grokboard.gateway.opus import duration_ms

    server = MockRealtimeServer(binary=True, hold_done=True, frames=5)
    await server.start()
    try:
        async with RealtimeBridge(server.url, "", binary=True, language="en") as rt:
            await rt.send_audio(b"\x00\x00" * 960)
            await rt.commit()
            packets = []
            async with asyncio.timeout(2):
                async for ev in rt.events():
                    if ev["type"] == "audio":
                        packets.append(ev["packet"])
                        server.allow_done.set()
                    if ev["type"] == "response.done":
                        break
            assert [duration_ms(p) for p in packets] == [60] * 5
            assert server.audio_bytes == 1920
            params = server.received[0]["session"]["audio"]
            assert params["input"]["format"] == {"type": "audio/pcm", "rate": 16000}
            assert params["output"]["format"]["type"] == "audio/opus"
            assert params["output"]["transport"] == "binary"
    finally:
        await server.stop()
