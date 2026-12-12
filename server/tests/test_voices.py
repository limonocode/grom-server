import pytest

from grokboard import voices
from grokboard.settings import DeviceSettings, session_update


def test_catalog_has_default_and_is_unique():
    assert voices.DEFAULT_VOICE in voices.VOICE_IDS
    assert len(set(voices.VOICE_IDS)) == len(voices.VOICE_IDS) == 28


def test_voice_ids_case_insensitive_and_validated():
    assert voices.normalize("Carina") == "carina"
    with pytest.raises(ValueError):
        voices.normalize("not-a-voice")


def test_stored_choice_is_applied_to_realtime_session():
    s = DeviceSettings.from_json({"voice": "Ursa"})
    ev = session_update(s, instructions="Be kind.")
    assert ev["type"] == "session.update"
    assert ev["session"]["voice"] == "ursa"
    assert DeviceSettings.from_json(s.to_json()).voice == "ursa"


def test_samples_generated_once_then_cached(tmp_path):
    calls = []

    def fake_tts(voice, text):
        calls.append(voice)
        return b"ID3fake"

    cache = voices.SampleCache(tmp_path, fake_tts)
    p1 = cache.get("eve")
    p2 = cache.get("EVE")
    assert p1 == p2 and p1.read_bytes() == b"ID3fake"
    assert calls == ["eve"] and cache.generated == 1
    cache.get("carina")
    assert cache.generated == 2


def test_catalog_and_sample_sync_uses_public_voices_only(tmp_path):
    import httpx

    seen = []

    def handler(request):
        import json

        assert request.headers["authorization"] == "Bearer ephemeral"
        assert request.url.host == "api.x.ai"
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "voices": [
                        {"voice_id": "Eve"},
                        {"voice_id": "private-123"},
                        {"voice_id": "carina"},
                    ]
                },
            )
        assert request.url.path == "/v1/tts"
        body = json.loads(request.content)
        assert body["language"] == "en" and body["text"] == voices.SAMPLE_TEXT
        seen.append(body["voice_id"])
        return httpx.Response(
            200, content=b"ID3" + bytes(5000), headers={"content-type": "audio/mpeg"}
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert voices.sync(tmp_path, "ephemeral", client)["generated"] == 0
        assert voices.sync(tmp_path, "ephemeral", client, limit=1)["generated"] == 1
        assert voices.sync(tmp_path, "ephemeral", client, limit=2)["generated"] == 1
        assert voices.sync(tmp_path, "ephemeral", client, limit=2)["generated"] == 0
    assert sorted(seen) == ["carina", "eve"]
    assert voices.available(tmp_path) == ("carina", "eve")
    assert voices.available(tmp_path / "missing") == voices.VOICE_IDS


def test_bad_provider_result_preserves_voice_cache(tmp_path):
    import httpx

    def handler(request):
        return httpx.Response(200, json={"voices": []})

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(ValueError),
    ):
        voices.sync(tmp_path, "ephemeral", client)
    assert voices.available(tmp_path) == voices.VOICE_IDS
