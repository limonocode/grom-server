"""Cross-board behavior and xAI contracts. No live credentials or external I/O."""

import asyncio
import base64
import json
import time

import httpx
import pytest

from grokboard.accounts import Store
from grokboard.background import agent
from grokboard.background.providers import document, from_environment, image
from grokboard.config import Config
from grokboard.device import ROUND, SQUARE
from grokboard.layers import Hooks


def live():
    return Config(backend="live", xai_api_key="test", public_url="https://board.example.org")


def board(**settings):
    store = Store()
    uid = store.create_user("test")
    device = store.bind_device(uid, store.issue_bind_code("unit"))
    store.set_settings(uid, device, settings)
    h = Hooks(store, uid, device, settings)
    h.jobs = {}
    return h


@pytest.mark.parametrize("hardware", [SQUARE, ROUND])
async def test_inventory_and_model_fallback(monkeypatch, hardware):
    monkeypatch.setenv("GB_REASONING_MODEL", "")
    monkeypatch.setenv("GB_ENABLE_TOOLS", "web_search,x_search,calculate,make_image")
    h = board(hardware=hardware)
    assert not from_environment(Config())
    h.providers = from_environment(live())
    assert h.providers["web_search"].keywords["model"] == "grok-4.3"
    assert h.providers["calculate"].keywords["search"] == "code_interpreter"
    tools = (await h.call("list_capabilities", {}))["available"]
    assert {"web_search", "x_search", "calculate"} <= set(tools)
    assert "make_image" not in tools
    assert "Use web_search" in h.instructions() and "Use x_search" in h.instructions()
    monkeypatch.setenv("GB_ENABLE_TOOLS", "")
    h.providers = from_environment(live())
    assert "Use web_search" not in h.instructions()
    assert not (await h.call("web_search", {"question": "New?"}))["ok"]


def test_references_require_owner_device_and_explicit_service(monkeypatch):
    cfg = live()
    scope = {"user_id": "a", "device_id": "b"}
    monkeypatch.setenv("GB_ENABLE_TOOLS", "xai")
    monkeypatch.setenv(
        "GB_REFERENCES",
        json.dumps(
            {
                "a/b": {
                    "collection": "books",
                    "url": "https://reference.example.org/mcp",
                    "read_tools": ["search_index"],
                }
            }
        ),
    )
    providers = from_environment(cfg, **scope)
    assert "search_files" in providers and "search_mcp" not in providers
    assert set(agent.MEDIA) <= providers.keys()
    monkeypatch.setenv("GB_ENABLE_TOOLS", "search_files,search_mcp")
    assert set(from_environment(cfg, **scope)) == {"search_files", "search_mcp"}
    assert not from_environment(cfg, user_id="other", device_id="b")
    assert not from_environment(cfg, user_id="a", device_id="other")
    assert not agent.reference_settings(
        {"url": "https://test.example.org", "read_tools": ["write_all"]}
    )
    monkeypatch.setenv("GB_REFERENCES", "{")
    assert not from_environment(cfg, **scope)


def reply(kind, source="https://docs.example.org/guide", name=None):
    return {
        "status": "completed",
        "output": [
            {"type": kind, "status": "completed", "name": name},
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": "Result.",
                        "annotations": [{"type": "url_citation", "url": source}],
                    }
                ],
            },
        ],
    }


@pytest.mark.parametrize(
    "name", ["x_keyword_search", "x_user_search", "x_semantic_search", "x_thread_fetch"]
)
def test_real_x_search_shapes(name):
    url = "https://x.com/example/status/1"
    result = agent.extract(reply("custom_tool_call", url, name), "x_search")
    assert result == "Result." and result.sources == [url]
    with pytest.raises(ValueError):
        agent.extract(reply("custom_tool_call", url, "unrelated"), "x_search")
    with pytest.raises(ValueError):
        agent.extract(
            reply("custom_tool_call", url.replace("x.com", "x.com.example.org"), name),
            "x_search",
        )


@pytest.mark.parametrize(
    "source",
    [
        "javascript:alert(1)",
        "file:///test",
        "http://test.example.org",
        "https://@test.example.org",
        None,
    ],
)
def test_unverifiable_search_rejected(source):
    with pytest.raises(ValueError):
        agent.extract(reply("web_search_call", source), "web_search")
    with pytest.raises(ValueError):
        agent.extract(reply("message"), "web_search")
    with pytest.raises(ValueError):
        agent.extract({**reply("web_search_call"), "status": "incomplete"}, "web_search")


@pytest.mark.parametrize("kind", ["web_search", "code_interpreter", "file_search", "mcp"])
async def test_responses_required(kind):
    def handle(request):
        data = json.loads(request.content)
        assert not data["store"] and data["tool_choice"] == "required"
        assert data["tools"][0]["type"] == kind
        if kind == "file_search":
            assert data["tools"][0]["vector_store_ids"] == ["books"]
        if kind == "mcp":
            assert data["tools"][0]["allowed_tools"] == ["read_docs"]
        return httpx.Response(200, json=reply(kind + "_call"))

    result = await agent.respond(
        "Example",
        key="test",
        model="test",
        search=kind,
        collection="books",
        mcp=("https://reference.example.org/mcp", ["read_docs"]),
        transport=httpx.MockTransport(handle),
    )
    assert result == "Result."


async def test_detached_result_and_isolation():
    h = board()
    wait = asyncio.Event()
    calls = []

    async def lookup(question):
        calls.append(question)
        await wait.wait()
        return agent.Answer(
            "A [source](https://docs.example.org/)", ["https://docs.example.org/"]
        )

    h.providers["web_search"] = lookup
    request = ("web_search", {"question": "Example?"}, "call")
    assert (await h.call(*request))["ok"]
    assert (await h.call(*request))["status"] == "started"
    await h.aclose()
    wait.set()
    await asyncio.gather(*h.jobs)
    assert calls == ["Example?"] and h.drain() == []
    (result,) = h.store.items(h.user_id, "inbox").values()
    assert result["sources"] == ["https://docs.example.org/"]
    assert result["status"] == "completed"
    assert not h.store.items(h.store.create_user("other"), "inbox")


@pytest.mark.parametrize("change", ["revoked", "opt_out", "extension_disabled"])
async def test_revocation_prevents_late_write(change):
    h = board(extras=["make_image"])
    wait = asyncio.Event()

    async def generate(prompt):
        await wait.wait()
        return "data:image/png;base64,iVBORw0KGgo="

    h.providers["make_image"] = generate
    assert (await h.call("make_image", {"prompt": "shape"}))["ok"]
    if change == "revoked":
        h.store.revoke(h.user_id, h.device_id)
    else:
        h.store.set_settings(
            h.user_id,
            h.device_id,
            {"memory": False} if change == "opt_out" else {"extras": []},
        )
    wait.set()
    await asyncio.gather(*h.jobs)
    assert not h.store.items(h.user_id, "inbox")
    assert not h.store.items(h.user_id, "artifacts")
    assert not h.drain()


async def test_private_work_cancels_and_limits():
    h = board(memory=False)
    wait = asyncio.Event()
    for _ in range(4):
        assert h.start(wait.wait)["ok"]
    assert not h.start(wait.wait)["ok"]
    await h.aclose()
    assert not h.jobs
    assert not h.store.items(h.user_id, "inbox")


async def test_result_delivery_and_timeout():
    h = board()
    assert h.start(lambda: asyncio.sleep(0, result="Readable [1] https://docs.example.org"))[
        "ok"
    ]
    await asyncio.gather(*h.jobs)
    assert h.drain() == ["Readable"]
    h.start(asyncio.Event().wait, timeout=0.005)
    await asyncio.gather(*h.jobs)
    assert h.drain() == ["I could not complete the request."]
    assert any(
        item["status"] == "failed" for item in h.store.items(h.user_id, "inbox").values()
    )


async def test_media_adapters():
    encoded = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
    url = "https://media.example.org/temporary"
    data_url = "data:image/png;base64," + encoded

    def fake(req):
        assert req.headers["authorization"] == "Bearer test"
        if req.url.path == "/v1/tts":
            return httpx.Response(200, content=b"ID3test")
        if req.url.path == "/v1/images/edits":
            assert json.loads(req.content)["image"]["url"] == data_url
            return httpx.Response(200, json={"data": [{"b64_json": encoded}]})
        if req.url.path == "/v1/videos/generations":
            assert json.loads(req.content)["duration"] == 5
            return httpx.Response(200, json={"request_id": "test"})
        if req.url.path == "/v1/responses":
            assert json.loads(req.content)["input"][0]["content"][1]["image_url"] == data_url
            return httpx.Response(200, json=reply("reasoning"))
        assert req.url.path == "/v1/videos/test"
        return httpx.Response(200, json={"status": "done", "video": {"url": url}})

    kwargs = {"key": "test", "transport": httpx.MockTransport(fake)}
    speech = await agent.narrate("Hello", language="en", voice="carina", **kwargs)
    assert document({"type": "speech", "text": speech}) == (
        "speech.mp3",
        b"ID3test",
        "audio/mpeg",
    )
    assert await agent.respond("Look", image=data_url, model="test", **kwargs) == "Result."
    assert await image("Edit", image=data_url, model="test", **kwargs) == data_url
    assert await agent.video("Test", model="test", image=data_url, **kwargs) == url
    assert document({"type": "video", "text": url})[2] == "text/uri-list"


async def test_image_selection_uses_only_this_owner():
    h = board(extras=["edit_image"])
    data = "data:image/png;base64,iVBORw0KGgo="

    async def edit(prompt, image):
        assert image == data
        return image

    h.providers["edit_image"] = edit
    photo = {"type": "image", "text": data, "created_at": 1}
    h.store.put(h.store.create_user("other"), "artifacts", "other", photo)
    assert not (await h.call("edit_image", {"prompt": "Test"}))["ok"]
    h.store.put(h.user_id, "artifacts", "own", photo)
    assert (await h.call("edit_image", {"prompt": "Test"}))["ok"]
    await asyncio.gather(*h.jobs)
    assert len(h.store.items(h.user_id, "artifacts")) == 2


async def test_short_conversation_followup_and_forgetting():
    h = board(observer=True, extras=["review_week"])
    h.user("I have a piano lesson")
    h.assistant("Have you picked a piece?")
    other = Hooks(h.store, h.user_id, "second", {"observer": True})
    await h.call("set_reminder", {"text": "Recital", "delay_seconds": 600})
    prompt = other.instructions()
    assert "piano lesson" in prompt and "picked a piece" in prompt
    assert "Recital" in prompt and "Never assume an outcome" in prompt
    assert "Recital" not in Hooks(h.store, h.user_id, "second", {}).instructions()
    assert "piano" not in Hooks(h.store, h.user_id, "second", {"memory": False}).instructions()
    await h.call("forget", {"key": "likes"})
    assert "piano" not in other.instructions()
    assert not (await h.call("review_week", {}))["ok"]


def test_context_expiry_and_tone(monkeypatch):
    h = board()
    h.user("I am curious why")
    prompt = Hooks(h.store, h.user_id, "second", {}).instructions()
    assert "curious" in prompt and "acknowledge the specific concern" in prompt
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 8 * 86400)
    assert "curious why" not in Hooks(h.store, h.user_id, "second", {}).instructions()


def test_realtime_route_never_enables_a_disabled_provider(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("GB_ENABLE_TOOLS", "web_search,calculate")
    h = board()
    h.providers = from_environment(live())
    monkeypatch.setenv("GB_REALTIME_SEARCH", "web_search,x_search,calculate")
    s = SimpleNamespace(config=live(), hooks=h)
    tools = agent.voice_tools(s)
    assert {"type": "web_search"} in tools
    assert {"type": "x_search"} not in tools
    assert not any(t.get("name") == "web_search" for t in tools)
    assert any(t.get("name") == "calculate" for t in tools)
    s.config = Config()
    assert agent.voice_tools(s) == h.schemas()


async def test_last_result_after_reconnect_is_owner_scoped():
    h = board()
    assert h.start(lambda: asyncio.sleep(0, result="Shape"), kind="calculate")["ok"]
    await asyncio.gather(*h.jobs)
    other = Hooks(h.store, h.user_id, "other", {})
    assert (await other.call("last_result", {}))["result"] == "Shape"
    stranger = Hooks(h.store, h.store.create_user("other"), "other", {})
    assert not (await stranger.call("last_result", {}))["ok"]
    h.settings["memory"] = False
    assert not (await h.call("last_result", {}))["ok"]
