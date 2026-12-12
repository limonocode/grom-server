"""Opt-in tools are tested with deterministic local providers, never a live request."""

import asyncio

import pytest

from grokboard.accounts import Store
from grokboard.layers import EXTRA_TOOLS, Hooks


@pytest.fixture
def hooks():
    store = Store()
    uid = store.create_user("test")
    return Hooks(store, uid, "board", {"extras": list(EXTRA_TOOLS)})


async def test_disabled_tools_and_providers_fail_closed(hooks):
    names = {s["name"] for s in hooks.schemas()}
    assert {"make_table", "make_diagram", "review_week"} <= names
    assert not names.intersection(
        {"make_image", "news", "ambient", "radio", "projector"}
    )
    hooks.settings["extras"] = []
    assert not (await hooks.call("make_diagram", {"steps": "A -> B"}))["ok"]
    assert not hooks.store.items(hooks.user_id, "artifacts")


async def test_table_diagram_and_review(hooks):
    for name, args, expected in [
        ("make_diagram", {"steps": "A -> <test> -> B"}, "&lt;test&gt;"),
        ("make_table", {"rows": "Item,Price\nCoffee,3"}, "Coffee"),
        ("review_week", {}, "How to make coffee?"),
    ]:
        hooks.user("How to make coffee?")
        reply = await hooks.call(name, args)
        assert reply["ok"]
        result = hooks.store.items(hooks.user_id, "artifacts")[reply["id"]]
        assert expected in result["text"]
    assert not (await hooks.call("make_table", {"rows": "one,two\njust one"}))["ok"]
    assert not (await hooks.call("make_diagram", {"steps": "one"}))["ok"]
    hooks.settings["memory"] = False
    assert not (await hooks.call("review_week", {}))["ok"]


async def test_news_and_picture(hooks):
    async def search(question):
        assert "coffee" in question
        return "Coffee report"

    async def image(prompt):
        return "data:image/png;base64,iVBORw0KGgo="

    hooks.providers.update(web_search=search, make_image=image)
    for name, args in [
        ("news", {"topic": "coffee"}),
        ("make_image", {"prompt": "Coffee tree"}),
    ]:
        started = await hooks.call(name, args)
        assert started["status"] == "started"
        await asyncio.wait_for(hooks.results_ready.wait(), timeout=1)
        assert hooks.drain()
    result = hooks.store.items(hooks.user_id, "artifacts")
    assert {item["type"] for item in result.values()} == {"image", "news"}


@pytest.mark.parametrize(
    ("tool", "preset"), [("ambient", "rain"), ("radio", "drone"), ("projector", "mute")]
)
async def test_media_and_projector_are_scoped(hooks, tool, preset):
    calls = []

    async def adapter(*, device_id, preset):
        calls.append((device_id, preset))
        return True

    hooks.providers[tool] = adapter
    assert not (await hooks.call(tool, {"preset": "arbitrary command"}))["ok"]
    assert (await hooks.call(tool, {"preset": preset}))["ok"]
    assert calls == [("board", preset)]


async def test_delivery_needs_request_and_owner_bound_artifact(hooks):
    sent = []

    async def send_file(chat, artifact):
        sent.append((chat, artifact["text"]))
        return True

    hooks.providers["telegram_file"] = send_file
    hooks.store.put(hooks.user_id, "links", "telegram", {"chat_id": "42"})
    new = await hooks.call("make_table", {"rows": "Item,Price\nCoffee,3"})
    args = {"id": new["id"]}
    assert not (await hooks.call("send_artifact", args))["ok"]
    hooks.user("Send the table to Telegram")
    assert not (await hooks.call("send_artifact", {"id": "nonexistent"}))["ok"]
    assert (await hooks.call("send_artifact", args))["ok"]
    assert not (await hooks.call("send_artifact", args))["ok"]
    assert len(sent) == 1 and sent[0][0] == "42" and "Coffee" in sent[0][1]


async def test_no_accidental_telegram_send(hooks):
    sent = []

    async def send(chat, text):
        sent.append((chat, text))
        return True

    hooks.providers["telegram_send"] = send
    hooks.store.put(hooks.user_id, "links", "telegram", {"chat_id": "42"})
    for phrase in ("Do not send it to Telegram", "Hello", "What is Telegram?"):
        hooks.user(phrase)
        assert not (await hooks.call("telegram_send", {"text": "Hey"}))["ok"]
    assert not sent
    hooks.user("Please send my note to Telegram")
    assert (await hooks.call("telegram_send", {"text": "Hey"}))["ok"]
    assert sent == [("42", "Hey")]


def test_document_types_are_fixed():
    from grokboard.background.providers import document

    name, binary, mime = document(
        {"type": "image", "text": "data:image/png;base64,iVBORw0KGgo="}
    )
    assert (name, binary[:4], mime) == ("image.png", b"\x89PNG", "image/png")
    assert document({"type": "table", "text": "one,two"})[0] == "table.csv"
    with pytest.raises(ValueError):
        document({"type": "../unsafe", "text": "invalid"})


async def test_collection_and_supported_document(hooks):
    from grokboard.background.providers import document

    async def search(question):
        assert "comedy" in question
        return "One fictional title with source."

    assert not (await hooks.call("find_media", {"topic": "comedy"}))["ok"]
    hooks.providers["web_search"] = search
    assert (await hooks.call("find_media", {"topic": "comedy"}))["status"] == "started"
    await asyncio.wait_for(hooks.results_ready.wait(), timeout=1)
    item = next(iter(hooks.store.items(hooks.user_id, "artifacts").values()))
    assert item["type"] == "find_media"
    assert document(item)[0] == "find_media.txt"


async def test_image_and_local_adapter_http_contract():
    import json

    import httpx

    from grokboard.background.providers import image, media

    def fake(req):
        if req.url.host == "api.x.ai":
            assert json.loads(req.content)["response_format"] == "b64_json"
            return httpx.Response(200, json={"data": [{"b64_json": "iVBORw0KGgo="}]})
        assert req.headers["authorization"] == "Bearer test"
        assert str(req.url) == "http://127.0.0.1:2345/v1/projector"
        assert json.loads(req.content) == {"preset": "mute", "device_id": "test-board"}
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(fake)
    assert (
        await image("Coffee", key="test", model="fake", transport=transport)
    ).startswith("data:image/png")
    assert await media(
        device_id="test-board",
        preset="mute",
        action="projector",
        key="test",
        port=2345,
        transport=transport,
    )


async def test_looping_ambient_on_one_board(hooks, monkeypatch, tmp_path):
    import wave

    from grokboard.background import from_environment
    from grokboard.config import Config

    with wave.open(str(tmp_path / "rain.wav"), "wb") as clip:
        clip.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        clip.writeframes(b"\x00\x01" * 1000)
    monkeypatch.setenv("GB_ENABLE_TOOLS", "ambient")
    monkeypatch.setenv("GB_AUDIO_DIR", str(tmp_path))
    hooks.providers = from_environment(Config(backend="live", xai_api_key="test"))
    assert not (await hooks.call("ambient", {"preset": "rain"}))["ok"]
    calls = []

    async def play(stream):
        if stream is None:
            calls.append(None)
            return True
        async for part in stream:
            calls.append(part)
            if len(calls) == 2:
                break
        await stream.aclose()
        return True

    hooks.media_call = play
    assert (await hooks.call("ambient", {"preset": "rain"}))["ok"]
    assert not (await hooks.call("ambient", {"preset": "stream"}))["ok"]
    assert (await hooks.call("ambient", {"preset": "stop"}))["ok"]
    assert calls == [b"\x00\x01" * 960, b"\x00\x01" * 960, None]


async def test_radio_decoder_uses_local_generated_mp3_only(monkeypatch):
    import shutil
    import subprocess

    import httpx

    from grokboard.background.audio import radio, streams

    if not shutil.which("ffmpeg"):
        pytest.skip("Optional FFmpeg is unavailable")
    monkeypatch.setenv("GB_RADIO_DRONE_URL", "http://example.invalid/test.mp3")
    monkeypatch.setenv("GB_RADIO_GROOVE_URL", "https://example.invalid/test.mp3")
    assert set(streams({"radio"}, network=True)["radio_streams"]) == {"groove"}
    sample = (
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=523:duration=1",
                "-f",
                "mp3",
                "pipe:1",
            ],
            capture_output=True,
            check=True,
            timeout=5,
        )
    ).stdout

    def response(req):
        assert str(req.url) == "https://example.invalid/test.mp3"
        return httpx.Response(200, content=sample)

    frames = [
        part
        async for part in radio(
            "https://example.invalid/test.mp3", transport=httpx.MockTransport(response)
        )
    ]
    assert len(frames) >= 16
    assert all(len(part) == 1920 for part in frames) and any(frames[1])


async def test_offline_radio_local_only(hooks, monkeypatch, tmp_path):
    import wave

    from grokboard.background import from_environment
    from grokboard.config import Config

    with wave.open(str(tmp_path / "groove.wav"), "wb") as clip:
        clip.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        clip.writeframes(b"\x00\x01" * 960)
    (tmp_path / "drone.wav").symlink_to(tmp_path / "groove.wav")
    (tmp_path / "random.wav").write_bytes(b"ignored")
    monkeypatch.setenv("GB_ENABLE_TOOLS", "ambient,radio,web_search")
    monkeypatch.setenv("GB_AUDIO_DIR", str(tmp_path))
    monkeypatch.setenv("GB_RADIO_DRONE_URL", "https://example.invalid/drone.mp3")
    hooks.providers = from_environment(Config())
    assert set(hooks.providers) == {"radio_streams"}
    assert set(hooks.providers["radio_streams"]) == {"groove"}

    async def play(stream):
        assert await anext(stream) == b"\x00\x01" * 960
        await stream.aclose()
        return True

    hooks.media_call = play
    assert (await hooks.call("radio", {"preset": "groove"}))["status"] == "queued"
    assert not (await hooks.call("radio", {"preset": "drone"}))["ok"]
    assert not (await hooks.call("radio", {"preset": "../other.wav"}))["ok"]
