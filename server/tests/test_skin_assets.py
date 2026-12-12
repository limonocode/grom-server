"""Language packs may replace only the three known, public poster images."""

import pytest
from starlette.testclient import TestClient

from grokboard.app import create_app
from grokboard.config import Config


@pytest.mark.parametrize("name", ["sky", "web2000", "web3010"])
def test_product_posters_are_self_contained(monkeypatch, name):
    monkeypatch.delenv("GB_SKIN_DIR", raising=False)
    with TestClient(create_app(Config())) as web:
        image = web.get(f"/static/skins/{name}.png")
        assert image.status_code == 200 and image.content.startswith(b"\x89PNG")
        assert image.headers["content-type"] == "image/png"


def test_overlay_does_not_expose_other_files(tmp_path, monkeypatch):
    (tmp_path / "sky.png").write_bytes(b"preview")
    (tmp_path / "hidden.png").write_bytes(b"private")
    (tmp_path / "settings.json").write_text("{}")
    monkeypatch.setenv("GB_SKIN_DIR", str(tmp_path))
    with TestClient(create_app(Config())) as web:
        assert web.get("/static/skins/sky.png").content == b"preview"
        assert web.get("/static/skins/hidden.png").status_code == 404
        assert web.get("/static/skins/settings.json").status_code == 404


def test_retry_phrase_uses_only_valid_pack_and_safe_language(monkeypatch, tmp_path):
    import shutil

    from grokboard.gateway import playback

    with playback.wave.open(
        str(playback.Path(playback.__file__).with_name("retry.wav")), "rb"
    ) as wav:
        assert wav.getframerate() == 16000
    monkeypatch.setenv("GB_PROMPT_DIR", str(tmp_path))
    assert playback.prompt_file("../../escape").name == "retry.wav"
    alt = tmp_path / "fr-retry.wav"
    shutil.copyfile(playback.prompt_file("en"), alt)
    assert playback.prompt_file("fr-FR") == alt
    assert list(playback.retry_phrase("fr-FR"))
