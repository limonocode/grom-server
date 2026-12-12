import pytest

from grokboard import wakeword


def test_preset():
    s = wakeword.validate("preset", "hi_esp")
    assert s["model"] == "wn9_hiesp"


def test_custom_phrase_rules():
    assert wakeword.validate("custom", "Hey Desk Buddy")["phrase"] == "hey desk buddy"
    for bad in ["hi", "x" * 40, "hello 123", "one two three four five"]:
        with pytest.raises(ValueError):
            wakeword.validate("custom", bad)


def test_unknown_mode_and_preset():
    with pytest.raises(ValueError):
        wakeword.validate("magic", None)
    with pytest.raises(ValueError):
        wakeword.validate("preset", "alexa")


def test_device_message_with_model_download():
    msg = wakeword.device_message(wakeword.validate("preset", "ni_hao_xiaozhi"),
                                  model_url="https://example.invalid/srmodels.bin", sha256="00" * 32)
    assert msg["type"] == "settings"
    assert msg["wake"]["model_url"].startswith("https://")
