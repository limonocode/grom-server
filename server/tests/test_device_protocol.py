import os

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from grokboard.app import create_app
from grokboard.config import Config

D = {"Device-Id": "board-1", "Client-Id": "client-1"}
OTA = "/xiaozhi/ota/"
API = "/api/v1/"
ORIGIN = "http://127.0.0.1:8080"


@pytest.fixture
def web():
    app = create_app(Config())
    with TestClient(app, base_url=ORIGIN) as client:
        client.headers.update({"Origin": ORIGIN})
        yield client


def signup(client, name="alice", role="user"):
    code = client.app.state.store.invite(role)
    resp = client.post(
        API + "auth/register",
        json={"name": name, "password": "a long password!", "invite": code},
    )
    assert resp.status_code == 200, resp.text
    client.headers["X-CSRF-Token"] = resp.json()["csrf"]
    return resp.json()["csrf"]


def bound(client):
    code = client.post(OTA, headers=D, json={}).json()["activation"]["code"]
    r = client.post(API + "devices/bind", json={"code": code})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_ota_check(web):
    assert web.get("/healthz").json()["ok"]
    assert web.get(OTA).status_code == 200
    assert web.post(OTA, json={}).status_code == 400
    a = web.post(OTA, headers=D, json={}).json()
    assert len(a["activation"]["code"]) == 6
    assert "websocket" not in a
    assert web.post(OTA + "activate", headers=D, json={}).status_code == 202
    assert (
        web.post(API + "devices/bind", json={"code": a["activation"]["code"]}).status_code
        == 401
    )
    signup(web)
    ident = bound(web)
    assert web.post(OTA + "activate", headers=D, json={}).status_code == 200
    ws = web.post(OTA, headers=D, json={}).json()["websocket"]
    assert ws["url"] == "ws://127.0.0.1:8080/xiaozhi/v1/" and ws["token"]
    assert "token" not in web.post(OTA, headers=D, json={}).json()["websocket"]
    assert web.post(OTA, headers={**D, "Client-Id": "other"}, json={}).status_code == 403
    assert web.delete(API + "devices/" + ident).status_code == 200
    assert "activation" in web.post(OTA, headers=D, json={}).json()


def test_network_probes_leave_the_pairing_claim_untouched(web):
    signup(web)
    ident = bound(web)
    store = web.app.state.store
    before = dict(store.lookup(D["Device-Id"], D["Client-Id"]))
    assert before["id"] == ident and before["token"] is None
    for headers in (D, {}):
        response = web.get(OTA, headers=headers)
        assert response.json() == {"ok": True, "protocol": "xiaozhi"}
        assert web.head(OTA, headers=headers).status_code == 200
        assert store.lookup(D["Device-Id"], D["Client-Id"])["token"] is None
        assert dict(store.lookup(D["Device-Id"], D["Client-Id"])) == before
        assert response.headers["Cache-Control"] == "no-store"
    assert web.post(OTA, headers=D, json={}).json()["websocket"]["token"]


def test_upgrade_reuses_persistent_credential_and_settings(tmp_path):
    config = Config(
        db_path=str(tmp_path / "boards.db"),
        master_key=os.urandom(32),
        public_url="https://voice.example.invalid",
    )
    with TestClient(create_app(config), base_url=config.public_url) as web:
        web.headers["Origin"] = config.public_url
        signup(web)
        ident = bound(web)
        path = API + "devices/" + ident + "/settings"
        desired = {"voice": "eve", "skin": "web3010", "wake": {"mode": "touch_only"}}
        assert web.patch(path, json=desired).is_success
        saved = web.get(path).json()
        credential = web.post(OTA, headers=D, json={}).json()["websocket"]
        session = web.cookies["gb"]
    with TestClient(create_app(config), base_url=config.public_url) as web:
        web.cookies.set("gb", session)
        for version in ("0.1.0", "0.2.0"):
            metadata = {"language": "en", "application": {"version": version}}
            reply = web.post(OTA, headers=D, json=metadata).json()
            assert "activation" not in reply
            assert reply["websocket"] == {"url": credential["url"], "version": 1}
        assert web.get(path).json() == saved
        headers = {**D, "Authorization": "Bearer " + credential["token"]}
        with web.websocket_connect("/xiaozhi/v1/", headers=headers) as ws:
            ws.send_json({"type": "hello", "features": {"settings": True, "skin": True}})
            assert ws.receive_json()["type"] == "hello"
            settings = ws.receive_json()
            assert all(settings[key] == value for key, value in desired.items())
            assert "volume" not in settings
            ws.send_json({"type": "settings_ack", "ok": True})
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"
            [board] = web.get(API + "devices").json()
            assert board["id"] == ident and board["status"] == "applied"


def test_hello(web):
    signup(web)
    ident = bound(web)
    token = web.post(OTA, headers=D, json={}).json()["websocket"]["token"]
    for bad in ["", "wrong"]:
        with (
            pytest.raises(WebSocketDisconnect),
            web.websocket_connect(
                "/xiaozhi/v1/", headers={**D, "Authorization": "Bearer " + bad}
            ),
        ):
            pytest.fail("accepted invalid token")
    with web.websocket_connect(
        "/xiaozhi/v1/", headers={**D, "Authorization": "Bearer " + token}
    ) as ws:
        ws.send_json(
            {
                "type": "hello",
                "version": 1,
                "transport": "websocket",
                "audio_params": {
                    "format": "opus",
                    "sample_rate": 16000,
                    "channels": 1,
                    "frame_duration": 60,
                },
            }
        )
        assert ws.receive_json()["audio_params"]["sample_rate"] == 24000
        assert web.delete(API + "devices/" + ident).status_code == 200
        assert ws.receive()["type"] == "websocket.close"


def test_cabinet_csrf_and_isolation(web):
    assert web.get("/").status_code == 200
    signup(web)
    ident = bound(web)
    url = API + "devices/" + ident + "/settings"
    assert (
        web.patch(url, json={"voice": "eve"}, headers={"X-CSRF-Token": "wrong"}).status_code
        == 403
    )
    assert web.patch(url, json={"voice": "bad"}).status_code == 400
    assert (
        web.patch(url, json={"voice": "eve", "wake": {"mode": "touch_only"}}).status_code
        == 200
    )
    assert web.get(url).json()["voice"] == "eve"
    assert (
        web.put(API + "memory/facts", json={"key": "city", "value": "Lisbon"}).status_code
        == 200
    )
    assert "Lisbon" in web.get("/").text
    assert web.post(API + "auth/logout").status_code == 200
    signup(web, "bob")
    assert web.get(url).status_code == 403
    assert web.delete(API + "devices/" + ident).status_code == 403
    assert web.patch(url, json={"voice": "sal"}).status_code == 403
    assert "Lisbon" not in web.get(API + "me/export").text
    assert "Lisbon" not in web.get("/").text
    assert web.request("DELETE", API + "me", json={}).status_code in {400, 403}


def test_public_deployment_requires_origin_binding():
    app = create_app(Config(public_url="https://grom.example", master_key=os.urandom(32)))
    with TestClient(app, base_url="https://grom.example") as web:
        assert (
            web.post(
                API + "auth/login", headers={"Origin": "https://other.example"}, json={}
            ).status_code
            == 403
        )
        assert web.post(API + "auth/demo", json={}).status_code in {403, 404}


def test_account_lifecycle(web):
    signup(web, role="owner")
    invite = web.post(API + "admin/invites").json()["invite"]
    assert web.post(API + "auth/logout").status_code == 200
    user = {"name": "guest", "password": "a long password!", "invite": invite}
    assert web.post(API + "auth/register", json=user).status_code == 200
    assert web.post(API + "auth/register", json={**user, "name": "another"}).status_code == 403
    assert (
        web.post(
            API + "auth/login", json={**user, "password": "incorrect password"}
        ).status_code
        == 401
    )
    login = web.post(API + "auth/login", json=user)
    assert login.status_code == 200
    web.headers["X-CSRF-Token"] = login.json()["csrf"]
    assert web.post(API + "admin/invites").status_code == 403
    assert web.request("DELETE", API + "me", json={"confirm": "guest"}).status_code == 200
    assert web.get(API + "me").status_code == 401
    assert web.post(API + "auth/login", json=user).status_code == 401


def test_private_file_download(web):
    signup(web)
    uid = web.get(API + "me").json()["uid"]
    name = "a" * 32
    web.app.state.store.put(
        uid, "artifacts", name, {"type": "table", "text": "product,amount\ncoffee,2"}
    )
    resp = web.get(API + "artifacts/" + name)
    assert "coffee" in resp.text and resp.headers["content-disposition"].startswith(
        "attachment"
    )
    web.post(API + "auth/logout")
    signup(web, "bob")
    assert web.get(API + "artifacts/" + name).status_code == 404


def test_telegram_link_needs_verified_private_chat(web, monkeypatch):
    signup(web)
    endpoint = API + "integrations/telegram/"
    assert web.post(endpoint + "link").status_code == 409
    secret = os.urandom(24).hex()
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", secret)
    text = web.post(endpoint + "link").json()["command"]
    payload = {"message": {"chat": {"type": "private", "id": 123}, "text": text}}
    web.post(API + "auth/logout")
    assert web.post(endpoint + "confirm", json=payload).status_code == 403
    headers = {"X-Telegram-Bot-Api-Secret-Token": secret}
    assert web.post(endpoint + "confirm", json=payload, headers=headers).is_success
    assert web.post(endpoint + "confirm", json=payload, headers=headers).status_code == 403


def test_forms_cannot_submit_sensitive_data_in_urls(web):
    from html.parser import HTMLParser

    class Forms(HTMLParser):
        def __init__(self):
            super().__init__()
            self.methods = []

        def handle_starttag(self, tag, attrs):
            if tag == "form":
                self.methods.append(dict(attrs).get("method", "get").lower())

    def check():
        response = web.get("/")
        forms = Forms()
        forms.feed(response.text)
        assert forms.methods and set(forms.methods) == {"post"}
        assert "form-action 'none'" in response.headers["Content-Security-Policy"]

    check()
    signup(web, role="owner")
    bound(web)
    check()


def test_deletion_revokes_all_tokens_before_socket_cleanup(web, monkeypatch):
    from grokboard import web as dashboard

    signup(web)
    ident = bound(web)
    token = web.post(OTA, headers=D, json={}).json()["websocket"]["token"]
    store = web.app.state.store
    uid = store.user_for_device(D["Device-Id"])
    store.bind_device(uid, store.issue_bind_code("another-board", client_id="another-client"))
    second = store.claim("another-board", "another-client")
    disconnect = dashboard.disconnect
    checked = []

    async def verify(state, board):
        with pytest.raises(PermissionError):
            store.authenticate(D["Device-Id"], D["Client-Id"], token)
        with pytest.raises(PermissionError):
            store.authenticate("another-board", "another-client", second)
        checked.append(board)
        await disconnect(state, board)

    monkeypatch.setattr(dashboard, "disconnect", verify)
    with web.websocket_connect(
        "/xiaozhi/v1/", headers={**D, "Authorization": "Bearer " + token}
    ) as ws:
        ws.send_json(
            {
                "type": "hello",
                "version": 1,
                "transport": "websocket",
                "audio_params": {
                    "format": "opus",
                    "sample_rate": 16000,
                    "channels": 1,
                    "frame_duration": 60,
                },
            }
        )
        assert ws.receive_json()["type"] == "hello"
        assert web.request("DELETE", API + "me", json={"confirm": "alice"}).status_code == 200
        assert ident in checked
        assert ws.receive()["type"] == "websocket.close"
    assert not web.app.state.online


def test_free_form_fact_label_survives_edits_and_export(web):
    signup(web)
    key = 'My contact #1 "home"'
    for value in ("old", "new"):
        res = web.put(API + "memory/facts", json={"key": key, "value": value})
        assert res.json() == {key: value}
    assert web.get(API + "me/export").json()["facts"] == {key: "new"}
    assert web.request("DELETE", API + "memory/facts", json={"key": key}).json() == {}


@pytest.fixture
def language_packs(tmp_path, monkeypatch):
    for code in ("fr", "de"):
        (tmp_path / (code + ".json")).write_text("{}")
    monkeypatch.setenv("GB_LOCALE_DIR", str(tmp_path))


def test_uninstalled_language_is_ignored_and_unavailable_in_dashboard(web, monkeypatch):
    monkeypatch.setenv("GB_LOCALE", "xx")
    monkeypatch.delenv("GB_LOCALE_DIR", raising=False)
    signup(web)
    ident = bound(web)
    url = API + "devices/" + ident + "/settings"
    web.post(OTA, headers=D, json={"language": "xx"})
    assert web.get(url).json()["language"] == "en"
    assert web.patch(url, json={"language": "de"}).status_code == 400


@pytest.mark.usefixtures("language_packs")
def test_skin_selector_and_language_default_at_pairing(web, monkeypatch):
    monkeypatch.setenv("GB_LOCALE", "en")
    signup(web)
    ident = bound(web)
    url = API + "devices/" + ident + "/settings"
    assert web.get(url).json()["skin"] == "sky"
    web.post(OTA, headers=D, json={"language": "de"})
    assert web.get(url).json()["language"] == "de"
    assert web.patch(url, json={"language": "fr"}).is_success
    web.post(OTA, headers=D, json={"language": "de"})
    assert web.get(url).json()["language"] == "fr"
    for value in (1, True, None, "../private", {}, [], "web2030"):
        assert web.patch(url, json={"skin": value}).status_code == 400
    for skin in ("sky", "web2000", "web3010"):
        assert web.patch(url, json={"skin": skin}).json()["skin"] == skin
        html = web.get("/").text
        assert f'data-skin="{skin}"' in html
        assert f'src="/static/skins/{skin}.png"' in html
        assert html.count('type="radio" name="skin"') == 3
        assert f'value="{skin}" checked' in html
    assert web.get(API + "devices").json()[0]["settings"]["skin"] == "web3010"


@pytest.mark.usefixtures("language_packs")
def test_activation_language_preference_is_only_a_default(web):
    signup(web)
    ident = bound(web)
    path = API + "devices/" + ident + "/settings"
    assert web.patch(path, json={"language": "fr"}).is_success
    assert web.post(OTA + "activate", headers=D, json={"language": "de"}).is_success
    assert web.post(OTA, headers=D, json={"language": "de"}).is_success
    assert web.get(path).json()["language"] == "fr"


def test_skin_negotiation_manual_change_and_new_dashboard_choice(web):
    signup(web)
    ident = bound(web)
    token = web.post(OTA, headers=D, json={}).json()["websocket"]["token"]
    url = API + "devices/" + ident + "/settings"
    headers = {**D, "Authorization": "Bearer " + token}
    assert web.patch(url, json={"skin": "web2000"}).is_success

    with web.websocket_connect("/xiaozhi/v1/", headers=headers) as ws:
        ws.send_json({"type": "hello", "features": {"settings": True, "skin": True}})
        assert ws.receive_json()["type"] == "hello"
        settings = ws.receive_json()
        assert settings["type"] == "settings" and settings["skin"] == "web2000"
        assert settings["wake"]["mode"] == "preset"
        ws.send_json({"type": "settings_ack", "ok": True})
        ws.send_json({"type": "skin_changed", "skin": "web3010"})
        ws.send_json({"type": "skin_changed", "skin": "invalid"})
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"
        assert web.get(url).json()["skin"] == "web3010"
        assert web.get(API + "devices").json()[0]["status"] == "applied"
        assert web.patch(url, json={"skin": "sky"}).is_success
        ws.send_json({"type": "settings_ack", "ok": True})
        ws.send_json({"type": "skin_changed", "skin": "web2000"})
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"
        assert web.get(url).json()["skin"] == "sky"
        assert web.get(API + "devices").json()[0]["status"] == "pending"


def test_manual_skin_change_requires_capability(web):
    signup(web)
    ident = bound(web)
    token = web.post(OTA, headers=D, json={}).json()["websocket"]["token"]
    with web.websocket_connect(
        "/xiaozhi/v1/", headers={**D, "Authorization": "Bearer " + token}
    ) as ws:
        ws.send_json({"type": "hello"})
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"type": "skin_changed", "skin": "web3010"})
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"
    assert web.get(API + "devices/" + ident + "/settings").json()["skin"] == "sky"


def test_dashboard_only_offers_installed_language_packs(web, monkeypatch, tmp_path):
    import json
    from html.parser import HTMLParser

    class Languages(HTMLParser):
        def __init__(self):
            super().__init__()
            self.capture = False
            self.values = []

        def handle_starttag(self, tag, attributes):
            attrs = dict(attributes)
            if tag == "select":
                self.capture = attrs.get("name") == "language"
            elif tag == "option" and self.capture:
                self.values.append(attrs["value"])

    def choices():
        parser = Languages()
        parser.feed(web.get("/").text)
        return parser.values

    monkeypatch.delenv("GB_LOCALE_DIR", raising=False)
    monkeypatch.delenv("GB_UI_TRANSLATIONS", raising=False)
    signup(web)
    bound(web)
    assert choices() == ["en"]
    packs = tmp_path / "packs"
    packs.mkdir()
    (packs / "de.json").write_text("{}")
    ui = tmp_path / "ui.json"
    ui.write_text(
        json.dumps(
            {
                "lang": "de",
                "language_de": "Deutsch",
                "Clouds": "Wolken",
                "Invalid login": "Anmeldung fehlgeschlagen",
            }
        )
    )
    monkeypatch.setenv("GB_LOCALE_DIR", str(packs))
    monkeypatch.setenv("GB_UI_TRANSLATIONS", str(ui))
    assert set(choices()) == {"en", "de"}
    page = web.get("/").text
    assert "Deutsch" in page and "Wolken" in page and "Anmeldung fehlgeschlagen" in page


@pytest.mark.usefixtures("language_packs")
def test_skins_keep_each_boards_preferences_independent(web, monkeypatch):
    monkeypatch.setenv("GB_LOCALE", "en")
    signup(web)
    first = bound(web)
    headers = {"Device-Id": "board-2", "Client-Id": "client-2"}
    code = web.post(OTA, headers=headers, json={"language": "de"}).json()["activation"]["code"]
    second = web.post(API + "devices/bind", json={"code": code}).json()["id"]
    web.post(OTA + "activate", headers=headers, json={"language": "de"})
    assert web.patch(
        API + "devices/" + first + "/settings", json={"skin": "web3010"}
    ).is_success
    assert web.patch(
        API + "devices/" + second + "/settings", json={"skin": "web2000"}
    ).is_success
    devices = {item["id"]: item["settings"] for item in web.get(API + "devices").json()}
    assert (devices[first]["skin"], devices[first]["language"]) == ("web3010", "en")
    assert (devices[second]["skin"], devices[second]["language"]) == ("web2000", "de")
    html = web.get("/").text
    assert html.count('type="radio" name="skin"') == 6
    for skin in ("web2000", "web3010"):
        assert f'<article class="board" data-skin="{skin}">' in html
        assert html.count(f'value="{skin}" checked') == 1


def test_square_profile_and_protected_wake(web):
    from grokboard.device import ROUND, SQUARE

    signup(web)
    ident = bound(web)
    path = API + f"devices/{ident}/settings"
    assert web.post(OTA, headers=D, json={"board": {"type": SQUARE}}).status_code == 200
    saved = web.get(path).json()
    assert saved["hardware"] == SQUARE
    assert saved["wake"]["model"] == "local_template_v1"
    assert web.patch(path, json={"hardware": ROUND}).status_code == 400
    assert web.patch(path, json={"wake": {"mode": "preset", "preset": "hi_esp"}}).status_code == 400
    assert web.patch(path, json={"wake": {"mode": "touch_only"}}).status_code == 200
    assert web.post(OTA, headers=D, json={"board": {"type": ROUND}}).status_code == 200
    assert web.get(path).json()["hardware"] == SQUARE
    assert "Zhengchen 1.54" in web.get("/").text


def test_round_profile_does_not_offer_local_templates(web):
    from grokboard.device import ROUND

    signup(web)
    ident = bound(web)
    path = API + f"devices/{ident}/settings"
    web.post(OTA, headers=D, json={"board": {"type": ROUND}})
    assert web.get(path).json()["hardware"] == ROUND
    body = {"wake": {"mode": "preset", "preset": "local_phrase"}}
    assert web.patch(path, json=body).status_code == 400
    assert "SpotPear 1.28" in web.get("/").text
