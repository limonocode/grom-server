"""Public XiaoZhi messages over an in-process ASGI connection."""

import asyncio
import json
import time
from contextlib import asynccontextmanager

from starlette.websockets import WebSocket

from grokboard.config import Config
from grokboard.gateway import serve
from grokboard.gateway.opus import Decoder, Encoder, duration_ms

HELLO = {
    "type": "hello",
    "version": 1,
    "transport": "websocket",
    "audio_params": {
        "format": "opus",
        "sample_rate": 16000,
        "frame_duration": 60,
        "channels": 1,
    },
}
START = {"type": "listen", "state": "start", "mode": "manual"}
STOP = {"type": "listen", "state": "stop"}


class Hooks:
    def __init__(self):
        self.say_queue = asyncio.Queue()
        self.users, self.assistants, self.calls = [], [], []
        self.closed = False
        self.safe = None
        self.ack = None

    def instructions(self):
        return "Reply briefly."

    def schemas(self):
        return []

    def user(self, text):
        self.users.append(text)
        return self.safe

    def assistant(self, text):
        self.assistants.append(text)
        return "neutral"

    def emotion(self, text):
        return "happy"

    def drain(self):
        return []

    async def call(self, name, arguments, call_id=""):
        self.calls.append((name, arguments, call_id))
        return {"ok": True}

    def settings_ack(self, ok, error):
        self.ack = ok, error

    async def aclose(self):
        self.closed = True


class Board:
    def __init__(self):
        self.rx = asyncio.Queue()
        self.tx = asyncio.Queue()
        self.hooks = Hooks()

    def send(self, value):
        body = {"bytes": value} if isinstance(value, bytes) else {"text": json.dumps(value)}
        self.tx.put_nowait({"type": "websocket.receive", **body})

    def speak(self, frames=3):
        self.send(START)
        with Encoder() as enc:
            for _ in range(frames):
                self.send(enc.encode(b"\x00\x10" * 960))
        self.send(STOP)

    async def read(self):
        msg = await asyncio.wait_for(self.rx.get(), 3)
        if "bytes" in msg:
            return msg["bytes"]
        if "text" in msg:
            return json.loads(msg["text"])
        return msg

    async def until(self, kind, state=None):
        out = []
        while True:
            msg = await self.read()
            out.append(msg)
            if isinstance(msg, bytes):
                if kind == "audio":
                    return out
            elif msg["type"] == kind and (state is None or msg.get("state") == state):
                return out


@asynccontextmanager
async def board(*, features=None, **options):
    b = Board()
    ws = WebSocket({"type": "websocket"}, b.tx.get, b.rx.put)
    b.tx.put_nowait({"type": "websocket.connect"})
    await ws.accept()
    await b.read()
    b.task = asyncio.create_task(serve(ws, Config(**options), {"voice": "carina"}, b.hooks))
    try:
        b.send({**HELLO, "features": features or {}})
        hello = await b.read()
        assert hello["type"] == "hello" and hello["transport"] == "websocket"
        assert hello["audio_params"]["sample_rate"] == 24000
        assert hello["audio_params"]["frame_duration"] == 60
        yield b
    finally:
        b.tx.put_nowait({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(b.task, 3)
        assert b.hooks.closed


async def test_echo_short_and_long_play_at_realtime():
    async with board(backend="echo") as b:
        for count in (1, 8):
            b.speak(count)
            async with asyncio.timeout(2):
                start = time.monotonic()
                reply = await b.until("tts", "stop")
                elapsed = time.monotonic() - start
            packets = [packet for packet in reply if isinstance(packet, bytes)]
            assert len(packets) == count
            assert elapsed >= 0.055 * count
            with Decoder() as dec:
                assert all(len(dec.decode(packet)) == 2880 for packet in packets)
            assert [
                v.get("state") for v in reply if isinstance(v, dict) and v["type"] == "tts"
            ] == ["start", "sentence_start", "stop"]


async def test_abort_discards_queued_audio_and_next_ping_has_no_tail():
    async with board() as b:
        b.speak()
        first = await b.until("audio")
        assert any(isinstance(v, dict) and v["type"] == "llm" for v in first)
        assert duration_ms(first[-1]) == 60
        b.send({"type": "abort"})
        await b.until("tts", "stop")
        await asyncio.sleep(0.15)
        b.send({"type": "ping"})
        assert (await b.read())["type"] == "pong"
        assert not b.hooks.assistants


async def test_idle_control_messages_do_not_reset_the_timer():
    async with board(idle_timeout_s=0.15) as b:
        for _ in range(3):
            b.send({"type": "ping"})
            await asyncio.sleep(0.04)
        await b.until("websocket.close")
        await asyncio.wait_for(b.task, 0.25)


async def test_extended_settings_only_after_capability_negotiation():
    async with board(features={"settings": True}) as b:
        assert (await b.read())["voice"] == "carina"
        b.send({"type": "settings_ack", "ok": False, "error": "unknown-wake"})
        b.send({"type": "ping"})
        assert (await b.read())["type"] == "pong"
        assert b.hooks.ack == (False, "unknown-wake")


async def test_first_audio_before_done_then_abort_cancels_upstream(mock_xai):
    mock_xai.allow_done.clear()
    mock_xai.frames = 80
    async with board(mock_url=mock_xai.url) as b:
        b.speak()
        await b.until("audio")
        assert mock_xai.connected == 1
        b.send({"type": "abort"})
        await b.until("tts", "stop")
        await asyncio.sleep(0.15)
        assert not b.hooks.assistants
        assert any(ev["type"] == "response.cancel" for ev in mock_xai.received)
        b.send({"type": "ping"})
        assert (await b.read())["type"] == "pong"
    await asyncio.wait_for(mock_xai.all_closed.wait(), 1)
    assert mock_xai.connected == 0


async def test_abort_with_ready_upstream_packet_cannot_restart_playback(mock_xai, monkeypatch):
    """Make an already queued packet runnable just before the old reader is cancelled."""
    from grokboard.gateway.session import Session
    from grokboard.realtime import RealtimeBridge

    waiting, release = asyncio.Event(), asyncio.Event()
    events, interrupt = RealtimeBridge.events, Session.interrupt
    sessions = []

    async def buffered(rt):
        count = 0
        async for event in events(rt):
            if event["type"] == "audio":
                count += 1
                if count == 4:
                    waiting.set()
                    await release.wait()
            yield event

    async def abort(session, notify=True):
        if notify and session.playback:
            sessions.append(session)
            release.set()
        await interrupt(session, notify)

    monkeypatch.setattr(RealtimeBridge, "events", buffered)
    monkeypatch.setattr(Session, "interrupt", abort)
    mock_xai.frames = 8
    mock_xai.allow_done.clear()
    async with board(mock_url=mock_xai.url) as b:
        b.speak()
        await b.until("audio")
        await asyncio.wait_for(waiting.wait(), 2)
        b.send({"type": "abort"})
        await b.until("tts", "stop")
        b.send({"type": "ping"})
        assert await b.read() == {"type": "pong", "session_id": sessions[0].id}
        assert sessions[0].playback is None


async def test_repack_audio_first_and_only_then_reply_to_tool(mock_xai):
    mock_xai.audio_first, mock_xai.frames, mock_xai.frame_ms = True, 8, 20
    mock_xai.tool_call = {"name": "get_time", "arguments": {}}
    async with board(mock_url=mock_xai.url) as b:
        b.speak()
        first = await b.until("audio")
        assert not any(e["type"] == "response.create" for e in mock_xai.received)
        first += await b.until("tts", "stop")
        assert [duration_ms(v) for v in first if isinstance(v, bytes)] == [60] * 3
        await b.until("tts", "stop")
        assert b.hooks.calls == [("get_time", {}, "call_1")]
        assert b.hooks.assistants == [mock_xai.reply_text, "Done."]


async def test_force_message_suppresses_regular_reply(mock_xai):
    mock_xai.frames = 2
    async with board(mock_url=mock_xai.url) as b:
        b.hooks.safe = "Local help"
        b.speak()
        await b.until("tts", "stop")
        assert b.hooks.assistants == ["Local help"]
        [forced] = [
            e["item"] for e in mock_xai.received if e["type"] == "conversation.item.create"
        ]
        assert forced == {
            "type": "force_message",
            "role": "assistant",
            "interruptible": False,
            "content": [{"type": "output_text", "text": "Local help"}],
        }


async def test_disconnect_retries_only_on_next_turn(mock_xai):
    mock_xai.drop_once, mock_xai.frames = True, 1
    async with board(mock_url=mock_xai.url) as b:
        b.speak()
        await b.until("tts", "stop")
        assert len(mock_xai.paths) == 1
        b.speak()
        await b.until("tts", "stop")
        assert len(mock_xai.paths) == 2
        assert "conversation_id=test-conversation" in mock_xai.paths[-1]
        assert b.hooks.assistants.count(mock_xai.reply_text) == 1


async def test_mcp_discovery_and_only_safe_controls_roundtrip():
    async with board(features={"mcp": True}) as b:

        async def rpc(method, result):
            req = (await b.read())["payload"]
            assert req["method"] == method
            b.send(
                {
                    "type": "mcp",
                    "payload": {"jsonrpc": "2.0", "id": req["id"], "result": result},
                }
            )
            return req

        await rpc("initialize", {"capabilities": {"tools": {}}})
        await rpc(
            "tools/list",
            {
                "tools": [
                    {"name": "self.audio_speaker.set_volume"},
                    {"name": "self.reboot"},
                ]
            },
        )
        b.send({"type": "ping"})
        assert (await b.read())["type"] == "pong"
        name = "self.audio_speaker.set_volume"
        assert b.hooks.device_tools == {name}
        assert not (await b.hooks.device_call("self.reboot", {}))["ok"]
        assert not (await b.hooks.device_call(name, {"volume": 101}))["ok"]
        calling = asyncio.create_task(b.hooks.device_call(name, {"volume": 53}))
        sent = await rpc("tools/call", {"content": [{"type": "text", "text": "ok"}]})
        assert sent["params"] == {"name": name, "arguments": {"volume": 53}}
        assert (await calling)["ok"]


async def test_auto_mode_detects_pause_with_network_mock(mock_xai):
    mock_xai.frames = 1
    async with board(mock_url=mock_xai.url) as b:
        b.send({**START, "mode": "auto"})
        with Encoder() as enc:
            b.send(enc.encode(b"\x00\x10" * 960))
        async with asyncio.timeout(1.5):
            await b.until("tts", "stop")
        assert b.hooks.assistants == [mock_xai.reply_text]


async def test_speech_started_drops_buffered_audio_after_done(mock_xai):
    mock_xai.frames = 20
    async with board(mock_url=mock_xai.url) as b:
        b.speak()
        await b.until("audio")
        [sock] = mock_xai.server.connections
        await sock.send(json.dumps({"type": "input_audio_buffer.speech_started"}))
        # Late, untagged audio can race the new turn. It must not restart TTS.
        with Encoder(24000) as enc:
            await sock.send(enc.encode(bytes(2880)))
        async with asyncio.timeout(0.35):
            await b.until("tts", "stop")
        assert not b.hooks.assistants
        await asyncio.sleep(0.12)
        b.send({"type": "ping"})
        assert (await b.read())["type"] == "pong"


async def test_timing_pairs_board_acoustic_marks_and_local_metrics(mock_xai):
    mock_xai.frames = 2
    async with board(mock_url=mock_xai.url, features={"timing": True}) as b:
        await asyncio.sleep(0.2)
        b.speak()
        [*_, start] = await b.until("tts", "start")
        await b.until("tts", "stop")
        [row] = b.hooks.timings
        assert row["turn_id"] == start["turn_id"]
        assert row["last_voice_rx_ms"] <= row["last_voice_tx_ms"]
        assert row["last_voice_tx_ms"] <= row["first_audio_rx_ms"] <= row["first_audio_tx_ms"]
        assert row["audible_start_ms"] is row["speech_end_ms"] is None
        for times in ((110, 0), (250, 420), (310, 540)):
            b.send(
                {
                    "type": "timing",
                    "turn_id": start["turn_id"],
                    "speech_end_ms": times[0],
                    "audible_start_ms": times[1],
                }
            )
        b.send({"type": "ping"})
        await b.until("pong")
        assert (row["speech_end_ms"], row["audible_start_ms"]) == (250, 420)
        assert b.hooks.realtime_seconds == 0
    assert b.hooks.realtime_seconds >= 0.12


async def test_idle_closes_upstream_during_unprompted_reminders(mock_xai):
    async with board(mock_url=mock_xai.url, idle_timeout_s=0.35) as b:
        b.hooks.say_queue.put_nowait("You have a reminder.")
        await b.until("audio")
        async with asyncio.timeout(0.6):
            await b.until("websocket.close")
        assert await b.task == "idle"
        assert not b.hooks.timings
    assert mock_xai.connected == 0


async def test_screen_data_requires_negotiation_and_an_allowed_shape():
    async with board() as b:
        assert not getattr(b.hooks, "screen_call", None)
    async with board(features={"screen": True}) as b:
        assert not await b.hooks.screen_call("wallpaper", {"slot": 7})
        assert not await b.hooks.screen_call("card", {"text": "x" * 1000})
        assert not await b.hooks.screen_call("url", {"url": "http://example.org"})
        for name, data in (
            ("weather", {"temp_c": 7}),
            ("wallpaper", {"slot": 1}),
            ("card", {"text": "Soon"}),
        ):
            assert await b.hooks.screen_call(name, data)
            event = await b.read()
            assert event["type"] == "screen"
            assert event["name"] == name and event["data"] == data


async def test_music_waits_for_a_free_line_and_stops_on_abort():
    closed = asyncio.Event()

    async def stream():
        try:
            while True:
                yield b"\x00\x10" * 960
        finally:
            closed.set()

    async with board(backend="echo") as b:
        b.speak(3)
        await b.until("audio")
        assert await b.hooks.media_call(stream())
        await b.until("tts", "stop")
        next_reply = await b.until("audio")
        assert duration_ms(next_reply[-1]) == 60
        b.send({"type": "abort"})
        await b.until("tts", "stop")
        await asyncio.wait_for(closed.wait(), 0.3)
        assert b.hooks.assistants == ["Echo"]
        assert await b.hooks.media_call(None)
        b.send({"type": "ping"})
        assert (await b.read())["type"] == "pong"


def captions(events, role=None):
    return [
        e
        for e in events
        if isinstance(e, dict)
        and e["type"] == "caption"
        and (role is None or e["role"] == role)
    ]


async def test_live_captions_replace_interim_text_and_follow_audio(mock_xai):
    mock_xai.partial_transcripts = ["My green", "My blue", "My blue car"]
    mock_xai.transcript = "My blue cart"
    mock_xai.reply_text = "The first part of the sentence then the next part."
    mock_xai.frames = 10
    async with board(mock_url=mock_xai.url, features={"captions": True}) as b:
        b.speak()
        events = await b.until("tts", "stop")
        assert (
            mock_xai.received[0]["session"]["audio"]["input"]["transcription"]["model"]
            == "grok-transcribe"
        )
        assert [e["text"] for e in captions(events, "user")] == [
            "",
            *mock_xai.partial_transcripts,
            mock_xai.transcript,
        ]
        assert b.hooks.users == [mock_xai.transcript]
        assert {e["turn_id"] for e in captions(events)} == {1}
        replies = captions(events, "assistant")
        assert len(replies) >= 2
        assert replies[0]["text"] != mock_xai.reply_text
        assert all(mock_xai.reply_text.startswith(e["text"]) for e in replies)
        assert replies[-1]["text"] == mock_xai.reply_text
        assert any(isinstance(v, bytes) for v in events[: events.index(replies[0])])
        assert sum(isinstance(v, bytes) for v in events[: events.index(replies[-1])]) >= 9
        b.speak()
        [reset] = await b.until("caption")
        assert (reset["turn_id"], reset["role"], reset["text"]) == (2, "user", "")


async def test_legacy_board_never_receives_captions(mock_xai):
    mock_xai.partial_transcripts = ["One", "One two"]
    mock_xai.frames = 1
    async with board(mock_url=mock_xai.url) as b:
        b.speak()
        events = await b.until("tts", "stop")
        assert not captions(events)
        assert (
            "model" not in mock_xai.received[0]["session"]["audio"]["input"]["transcription"]
        )
        assert any(
            isinstance(e, dict) and e["type"] == "stt" and e["text"] == mock_xai.transcript
            for e in events
        )


async def test_caption_correction_does_not_expose_tool_arguments(mock_xai):
    mock_xai.frames = 5
    mock_xai.allow_done.clear()
    mock_xai.reply_text = "An uncorrrected transcript."
    mock_xai.tool_call = {"name": "get_time", "arguments": {"value": "never display"}}
    async with board(mock_url=mock_xai.url, features={"captions": True}) as b:
        b.speak()
        events = await b.until("audio")
        [sock] = mock_xai.server.connections
        await sock.send(
            json.dumps(
                {
                    "type": "response.output_audio_transcript.done",
                    "transcript": "A corrected transcript.",
                }
            )
        )
        mock_xai.allow_done.set()
        events += await b.until("tts", "stop")
        assert captions(events, "assistant")[-1]["text"] == "A corrected transcript."
        events += await b.until("tts", "stop")
        assert "never display" not in str(captions(events))
        assert captions(events, "assistant")[-1]["text"] == "Done."


async def test_local_captions_stop_with_abort_and_do_not_leak_a_tail():
    async with board(features={"captions": True}) as b:
        b.speak()
        events = await b.until("audio")
        events += await b.until("caption")
        assert captions(events, "user")[-1]["text"] == "Mock speech"
        assert captions(events, "assistant")
        b.send({"type": "abort"})
        await b.until("tts", "stop")
        await asyncio.sleep(0.2)
        b.send({"type": "ping"})
        assert (await b.read())["type"] == "pong"


async def test_caption_suffix_respects_utf8_boundaries(mock_xai):
    mock_xai.frames = 1
    mock_xai.transcript = ("grün 🌿 apple " * 120) + "end\x00."
    async with board(mock_url=mock_xai.url, features={"captions": True}) as b:
        b.speak()
        events = await b.until("tts", "stop")
        text = captions(events, "user")[-1]["text"]
        assert len(text.encode("utf-8")) <= 1024
        assert text.startswith(("grün ", "🌿 ", "apple "))
        assert text.endswith(".") and "\x00" not in text and "\ufffd" not in text


async def test_caption_partial_before_response_created_is_not_a_final_user_turn(mock_xai):
    async with board(mock_url=mock_xai.url, features={"captions": True}) as b:
        b.send(START)
        async with asyncio.timeout(1):
            while not mock_xai.received:
                await asyncio.sleep(0.01)
        [sock] = mock_xai.server.connections

        async def send(kind, **fields):
            await sock.send(json.dumps(dict(type=kind, **fields)))

        await send("input_audio_buffer.speech_started")
        await send(
            "conversation.item.input_audio_transcription.updated", transcript="Set a timer"
        )
        await send("response.created")
        await send(
            "conversation.item.input_audio_transcription.completed", transcript="Set a time"
        )
        with Encoder(24000) as enc:
            await sock.send(enc.encode(bytes(2880)))
        await send("response.output_audio_transcript.delta", delta="Okay.")
        await send("response.done")
        events = await b.until("tts", "stop")
        assert [e["text"] for e in captions(events, "user")] == [
            "",
            "Set a timer",
            "Set a time",
        ]
        assert b.hooks.users == ["Set a time"]
        assert captions(events, "assistant")[-1]["text"] == "Okay."


async def test_no_late_captions_after_upstream_cancellation(mock_xai):
    mock_xai.allow_done.clear()
    mock_xai.frames = 70
    async with board(mock_url=mock_xai.url, features={"captions": True}) as b:
        b.speak()
        await b.until("audio")
        b.send({"type": "abort"})
        await b.until("tts", "stop")
        await asyncio.sleep(0.15)
        b.send({"type": "ping"})
        assert (await b.read())["type"] == "pong"
        assert not b.hooks.assistants
        mock_xai.reply_text = "Another reply"
        mock_xai.frames = 2
        b.speak()
        events = await b.until("tts", "stop")
        assert {e["turn_id"] for e in captions(events)} == {2}
        assert captions(events, "assistant")[-1]["text"] == "Another reply"


async def test_voice_tool_result_waits_for_playback_and_retains_sources(mock_xai):
    from grokboard.accounts import Store
    from grokboard.background.agent import Answer
    from grokboard.layers import Hooks as Conversation

    mock_xai.frames = 2
    mock_xai.tool_call = {"name": "web_search", "arguments": {"question": "Find the guide"}}
    release = asyncio.Event()
    calls = []

    async def lookup(question):
        calls.append(question)
        await release.wait()
        return Answer("Guide found.", ["https://docs.example.org/guide"])

    store = Store()
    uid = store.create_user("test")
    device = store.bind_device(uid, store.issue_bind_code("unit"))
    h = Conversation(store, uid, device, {})
    h.jobs = {}
    h.providers["web_search"] = lookup
    async with board(mock_url=mock_xai.url) as b:
        b.hooks.call = h.call
        b.hooks.schemas = h.schemas
        b.hooks.instructions = h.instructions
        b.hooks.drain = h.drain
        b.speak()
        await b.until("tts", "stop")
        await b.until("tts", "stop")
        assert calls == ["Find the guide"]
        outputs = [e["item"] for e in mock_xai.received if e["type"] == "conversation.item.create"]
        assert [item["type"] for item in outputs] == ["function_call_output"]
        assert json.loads(outputs[0]["output"])["status"] == "started"
        release.set()
        await b.until("tts", "stop")
        assert b.hooks.assistants[-1] == "Guide found."
        record, = store.items(uid, "inbox").values()
        assert record["sources"] == ["https://docs.example.org/guide"]
    await h.aclose()
    store.close()
