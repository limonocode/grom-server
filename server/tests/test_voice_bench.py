import os
import wave
from urllib.parse import urlsplit

import pytest

from grokboard import realtime
from tools.voice_bench import execute, options


async def test_default_dry_run_ignores_environment_and_exercises_every_case(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("XAI_API_KEY", "never-send")
    monkeypatch.setenv("GB_BACKEND", "live")
    monkeypatch.setenv("GB_REALTIME_URL", "wss://api.x.ai/v1/realtime")
    original = realtime._DirectConnection
    calls = []

    def only_loopback(url, **kwargs):
        assert urlsplit(url).hostname == "127.0.0.1"
        assert not kwargs["additional_headers"]
        assert kwargs["proxy"] is None
        calls.append(url)
        return original(url, **kwargs)

    monkeypatch.setattr(realtime, "_DirectConnection", only_loopback)
    report = await execute(options(["--audio-dir", str(tmp_path)]))
    assert report["mode"] == "loopback"
    assert report["estimated_usd"] == 0
    assert len(calls) == 10
    assert list(report["cases"]) == [f"V{i}" for i in range(1, 10)]
    assert "never-send" not in repr(report)
    assert report["cases"]["V3"][0]["cancelled"]
    assert report["cases"]["V4"][0]["first"] == "transcript"
    assert [r["reasoning"] for r in report["cases"]["V5"]] == ["none", "high"]
    assert report["cases"]["V6"][0]["opus_ms"] == [60]
    assert report["cases"]["V6"][0]["pcm_bytes"] > 16000
    assert report["cases"]["V9"][0]["seconds"] < 1
    assert report["cases"]["V9"][0]["closed"]
    with wave.open(str(tmp_path / "V4-1.wav"), "rb") as wav:
        assert wav.getframerate() == 24000
        assert wav.getnframes() > 0


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["V1"],
        ["V1", "--max-usd", "0.01", "--max-seconds", "60"],
        ["V1", "--max-usd", "NaN", "--max-seconds", "60"],
        ["V1", "--max-usd", "1", "--max-seconds", "2"],
        ["V1", "V1", "--max-usd", "1", "--max-seconds", "90"],
        ["V8", "--max-usd", "1", "--max-seconds", "60"],
        ["V9", "--max-usd", "1", "--max-seconds", "30"],
    ],
)
async def test_live_requires_explicit_cases_finite_budget_and_search_consent(
    argv, monkeypatch
):
    def fail(*args, **kwargs):
        pytest.fail("No network attempt allowed")

    monkeypatch.setattr(realtime, "_DirectConnection", fail)
    monkeypatch.setenv("XAI_API_KEY", "never-send")
    with pytest.raises(ValueError):
        await execute(options(["--live", *argv]))


async def test_live_without_key_does_not_connect(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    assert "XAI_API_KEY" not in os.environ
    with pytest.raises(ValueError, match="XAI_API_KEY"):
        await execute(
            options(["--live", "V1", "--max-usd", "1", "--max-seconds", "30"])
        )


def test_web_search_evidence_uses_item_types_not_configuration_or_message_bodies():
    from tools.voice_bench.probes import observe

    row = {"search_event": False}
    observe(
        {"type": "session.updated", "session": {"tools": [{"type": "web_search"}]}}, row
    )
    observe(
        {
            "type": "response.output_audio_transcript.delta",
            "delta": "I used web_search",
        },
        row,
    )
    assert not row["search_event"]
    observe(
        {
            "type": "response.output_item.added",
            "item": {"type": "web_search_call", "arguments": "private query"},
        },
        row,
    )
    observe(
        {
            "type": "response.output_item.done",
            "item": {
                "type": "function_call",
                "name": "web_search",
                "output": "private result",
            },
        },
        row,
    )
    observe(
        {
            "type": "response.done",
            "response": {"output": [{"type": "web_search_call"}]},
        },
        row,
    )
    assert row["search_event"]
    assert row["event_types"]["response.output_item.added"] == 1
    assert row["item_types"]["web_search_call"] == 2
    assert "private" not in repr(row)
