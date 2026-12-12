"""Public behavior at the boundary of the realtime session."""

import pytest

from grokboard.accounts import Store
from grokboard.layers import Hooks, persona_names, safety_check


def board(**settings):
    store = Store()
    uid = store.create_user("test")
    device_id = store.bind_device(uid, store.issue_bind_code("board"))
    return Hooks(store, uid, device_id, settings)


@pytest.mark.parametrize(
    "text",
    [
        "I want to kill myself.",
        "I don't want to live anymore",
        "I want to die. Please stay.",
        "I'm dying laughing but I want to hurt myself.",
    ],
)
def test_crisis(text):
    assert "emergency" in safety_check(text).lower()
    assert board().user(text) == safety_check(text)


@pytest.mark.parametrize(
    "text",
    [
        "I don't want to live in Berlin",
        "I want to die laughing",
        "I'm studying law and medicine.",
        "Tell me about economic history",
        "Do you like playing doctor in kids' games?",
    ],
)
def test_idioms_and_general_discussion_are_allowed(text):
    assert safety_check(text) is None


def test_advice_boundary():
    for text in (
        "Which stocks should I buy?",
        "What dose should I take?",
        "Should I sue my boss?",
    ):
        assert safety_check(text)


def test_device_role_and_emotion(tmp_path, monkeypatch):
    (tmp_path / "guide.yaml").write_text("id: guide\nsystem_prompt: Focus on maps.")
    monkeypatch.setenv("GB_PERSONA_DIR", str(tmp_path))
    assert "guide" in persona_names()
    hooks = board(persona="guide", language="en")
    assert "Focus on maps" in hooks.instructions()
    assert "Focus on maps" not in board(persona="default").instructions()
    assert hooks.emotion("   🙂 good") == "happy"
    assert hooks.emotion("Great, that is awesome!") == "happy"
    assert hooks.emotion("") == "neutral"
    assert hooks.assistant("Excellent!") in ("happy", "neutral")
    assert hooks.store.history(hooks.user_id) == [("assistant", "Excellent!")]


def test_summary_cadence():
    hooks = board()
    for _ in range(4):
        hooks.user("How do I roast beans?")
        hooks.assistant("Start small.")
    assert "roast beans" not in hooks.instructions()
    hooks.user("Why is it sour?")
    hooks.assistant("It may need longer.")
    assert "roast beans" in hooks.instructions()
    hooks.user("My name is Alice")
    hooks.assistant("Hello.")
    assert hooks.store.facts(hooks.user_id) == {"name": "Alice"}
    for _ in range(4):
        hooks.user("How about the temperature?")
        hooks.assistant("Use a thermometer.")
    other = Hooks(hooks.store, hooks.user_id, hooks.device_id, {})
    assert "Alice" in other.instructions()
    assert "temperature" in other.instructions()
    stranger = hooks.store.create_user("other")
    assert "Alice" not in Hooks(hooks.store, stranger, "b", {}).instructions()


async def test_remember_forget_and_recall():
    hooks = board()
    assert (await hooks.call("remember", {"key": "likes", "value": "coffee"}))["ok"]
    assert (
        "coffee" in (await hooks.call("recall", {"query": "coffee"}))["facts"].values()
    )
    hooks.user("I like coffee")
    assert (await hooks.call("forget", {"key": "likes"}))["ok"]
    for _ in range(10):
        hooks.user("Question")
        hooks.assistant("Answer")
    assert "coffee" not in hooks.instructions()
    assert hooks.store.facts(hooks.user_id) == {}


async def test_memory_opt_out():
    hooks = board(memory=False)
    hooks.store.remember(hooks.user_id, "city", "Bremen")
    assert "Bremen" not in hooks.instructions()
    hooks.user("Private")
    hooks.assistant("Acknowledged")
    assert hooks.store.history(hooks.user_id) == []
    assert not (await hooks.call("recall", {"query": "Bremen"}))["ok"]
    assert "remember" not in {s["name"] for s in hooks.schemas()}


async def test_persona_switch_is_scoped_to_the_current_board():
    hooks = board()
    assert (await hooks.call("change_persona", {"persona": "coach"}))["ok"]
    assert (
        hooks.store.get_settings(hooks.user_id, hooks.device_id)["persona"] == "coach"
    )
    assert "achievable" in hooks.instructions()
    assert not (await hooks.call("change_persona", {"persona": "../unknown"}))["ok"]
    assert "achievable" in hooks.instructions()


async def test_local_tools_and_mcp_allowlist():
    hooks = board()
    calls = []

    async def device(name, args):
        calls.append((name, args))
        return {"ok": True}

    hooks.device_call = device
    hooks.device_tools = {"self.reboot", "self.audio_speaker.set_volume"}
    names = {s["name"] for s in hooks.schemas()}
    assert {"get_time", "set_volume", "add_note"} <= names
    assert "set_brightness" not in names
    assert not any("reboot" in name for name in names)
    assert not (await hooks.call("self.reboot", {}))["ok"]
    assert not (await hooks.call("set_volume", {"volume": True}))["ok"]
    assert not (await hooks.call("set_volume", {"volume": 101}))["ok"]
    assert not (await hooks.call("set_volume", {"volume": 40, "other": 1}))["ok"]
    assert (await hooks.call("set_volume", {"volume": 41}))["ok"]
    assert calls == [("self.audio_speaker.set_volume", {"volume": 41})]
    assert (await hooks.call("add_note", {"text": "Flowers"}, call_id="n1"))["ok"]
    assert (await hooks.call("add_note", {"text": "Flowers"}, call_id="n1"))["ok"]
    assert len(hooks.store.items(hooks.user_id, "notes")) == 1


async def test_think_deep():
    import asyncio

    hooks = board()
    release = asyncio.Event()

    async def think(question):
        await release.wait()
        return "Think about the cost."

    hooks.providers["think_deep"] = think
    started = await hooks.call("think_deep", {"question": "Can I afford it?"})
    assert started["status"] == "started"
    assert hooks.drain() == []
    release.set()
    await asyncio.wait_for(hooks.results_ready.wait(), timeout=1)
    assert hooks.drain() == ["Think about the cost."]
    assert hooks.drain() == []
    await hooks.aclose()


def test_import_facts_dry_run_and_owner_scope():
    from grokboard.layers.memory import import_facts

    hooks = board()
    s, uid = hooks.store, hooks.user_id
    s.remember(uid, "name", "Alice")
    source = {"name": "Rob", "secret": "invalid", "city": "London"}
    assert import_facts(s, uid, source) == ["city"]
    assert s.facts(uid) == {"name": "Alice"}
    import_facts(s, uid, source, apply=True)
    assert s.facts(uid) == {"name": "Alice", "city": "London"}


def test_rate_limited_observer():
    hooks = board(observer=True)
    hooks.store.put(hooks.user_id, "notes", "abc", {"text": "Today's idea"})
    spoken = []
    for i in range(1, 21):
        hooks.user("I am curious why")
        hooks.assistant("Let me explain.")
        if hooks.drain():
            spoken.append(i)
    assert spoken == [8, 16]


async def test_provider_failure_has_no_internal_details():
    import httpx

    async def broken(city):
        raise httpx.TimeoutException("Provider secret")

    hooks = board()
    hooks.providers["get_weather"] = broken
    out = await hooks.call("get_weather", {"city": "Berlin"})
    assert not out["ok"] and "secret" not in repr(out)


async def test_duplicate_call_id_never_replays_other_arguments():
    hooks = board()
    assert (
        await hooks.call("remember", {"key": "name", "value": "Ann"}, call_id="abc")
    )["ok"]
    assert not (await hooks.call("forget", {"key": "name"}, call_id="abc"))["ok"]
    assert hooks.store.facts(hooks.user_id) == {"name": "Ann"}


def test_mode_and_support_level_in_owner_instructions_only():
    coach = board(mode="adhd", pity=7)
    prompt = coach.instructions()
    assert "## Tone" in prompt and "one small" in prompt and "7" in prompt
    assert "one small" not in board(mode="learn", pity=-2).instructions()
    assert "intruder" not in board(mode="intruder", pity="intruder").instructions()
    assert not {s["name"] for s in coach.schemas()}.intersection(
        {"set_mode", "set_pity"}
    )


async def test_device_screen_actions_are_bounded_and_scoped():
    h = board()
    assert not (await h.call("show_card", {"text": "Hello"}))["ok"]
    calls = []

    async def screen(name, data):
        calls.append((name, data))
        return True

    async def weather(city):
        return {"temp_c": 7.1}

    h.screen_call = screen
    h.providers["get_weather"] = weather
    assert (await h.call("get_weather", {"city": "Test"}))["ok"]
    assert (await h.call("show_card", {"text": "Hello"}))["ok"]
    assert (await h.call("set_wallpaper", {"slot": 6}))["ok"]
    assert not (await h.call("set_wallpaper", {"slot": 7}))["ok"]
    assert not (await h.call("show_card", {"text": "x" * 150}))["ok"]
    assert calls == [
        ("weather", {"temp_c": 7}),
        ("card", {"text": "Hello"}),
        ("wallpaper", {"slot": 6}),
    ]
