import json

from grokboard import emotions, locale, router


def test_default_locale_is_english():
    assert locale.load()["code"] == "en"


def test_private_overlay_locale(tmp_path, monkeypatch):
    pack = locale.load("en").copy()
    pack = json.loads(json.dumps(pack))
    pack["code"] = "xx"
    pack["commands"]["stop"] = "\\bhalt\\b"
    pack["emotion_lexicon"]["joy"] = ["zing"]
    (tmp_path / "xx.json").write_text(json.dumps(pack))
    monkeypatch.setenv("GB_LOCALE_DIR", str(tmp_path))
    locale.load.cache_clear()
    try:
        assert "xx" in locale.available()
        assert router.route("halt now", "xx") == ("command", "stop")
        assert emotions.detect_mood("zing zing", "xx") == "joy"
    finally:
        locale.load.cache_clear()
