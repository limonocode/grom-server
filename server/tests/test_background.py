import asyncio
import os

from grokboard.accounts import Store
from grokboard.background import from_environment, tick
from grokboard.config import Config
from grokboard.layers import Hooks


async def test_reminder_survives_restart_and_fires_once(tmp_path):
    key, p = os.urandom(32), str(tmp_path / "reminders.db")
    store = Store(p, master_key=key)
    uid = store.create_user("Alice")
    other = store.create_user("Bob")
    hooks = Hooks(store, uid, "board", {})
    args = {"text": "Beans", "delay_seconds": 120}
    saved = await hooks.call("set_reminder", args, call_id="abc")
    assert saved["ok"] and saved["channel"] == "inbox"
    assert saved == await hooks.call("set_reminder", args, call_id="abc")
    store.close()
    store = Store(p, master_key=key)
    await tick(store, store.user_ids(), now=saved["due_at"] - 1)
    assert not store.items(uid, "inbox")
    await tick(store, store.user_ids(), now=saved["due_at"])
    await tick(store, store.user_ids(), now=saved["due_at"] + 30)
    assert len(store.items(uid, "inbox")) == 1
    assert store.items(uid, "inbox")[saved["id"]]["text"] == "Beans"
    assert store.items(uid, "reminders")[saved["id"]]["sent_at"] == saved["due_at"]
    assert store.items(other, "inbox") == {}


async def test_concurrent_ticks_dispatch_once():
    store = Store()
    uid = store.create_user("Alice")
    store.put(
        uid, "reminders", "r", {"channel": "telegram", "text": "Ping", "due_at": 1}
    )
    events = []

    async def send(user, item):
        await asyncio.sleep(0)
        events.append((user, item["text"]))
        return True

    await asyncio.gather(*[tick(store, [uid], now=10, send=send) for _ in range(2)])
    assert events == [(uid, "Ping")]
    assert store.items(uid, "reminders")["r"]["sent_at"] == 10


async def test_failed_delivery_does_not_report_success():
    store = Store()
    uid = store.create_user("A")
    store.put(
        uid, "reminders", "r", {"channel": "telegram", "text": "Ping", "due_at": 1}
    )

    async def failed_send(user, item):
        raise TimeoutError()

    await tick(store, [uid], now=10, send=failed_send)
    outcome = store.items(uid, "reminders")["r"]
    assert outcome["status"] == "unconfirmed"
    assert not outcome.get("sent_at")


def test_offline_never_offers_network_tools(monkeypatch):
    monkeypatch.setenv("GB_ENABLE_TOOLS", "weather,telegram,think_deep")
    assert not from_environment(Config())


def test_delivery_policy_and_ttl():
    from grokboard.background import Policy, ResultQueue

    results = ResultQueue()
    results.put("Expired", turn=0, ttl=1)
    results.put("Private", turn=1, policy=Policy.SILENT)
    results.put("Later", turn=2)
    results.put("Urgent", turn=2, policy=Policy.INTERRUPT)
    assert results.drain(turn=3, idle=False) == ["Urgent"]
    assert results.drain(turn=3) == ["Later"]
    assert not results.ready.is_set()


async def test_http_adapters_use_injected_transport():
    import httpx

    from grokboard.background.providers import reason, weather

    def fake(req):
        if req.url.host == "geocoding-api.open-meteo.com":
            return httpx.Response(
                200, json={"results": [{"name": "A", "latitude": 10, "longitude": 5}]}
            )
        if req.url.host == "api.open-meteo.com":
            return httpx.Response(
                200, json={"current": {"temperature_2m": 10, "weather_code": 1}}
            )
        assert req.url.path == "/v1/responses"
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "Greetings"}],
                    }
                ]
            },
        )

    transport = httpx.MockTransport(fake)
    assert (await weather("Berlin", transport=transport))["temp_c"] == 10
    assert (
        await reason("Hi", key="fake", model="test", transport=transport) == "Greetings"
    )


def test_telegram_document_fake_transport(monkeypatch):
    from grokboard.background import providers

    class FakeConnection:
        status = 200

        def __init__(self, host, timeout):
            assert host == "api.telegram.org" and timeout == 5

        def request(self, method, path, body, headers):
            assert method == "POST"
            assert path == "/bottest/sendDocument"
            assert b'filename="table.csv"' in body and b"test row" in body
            assert headers["Content-Type"].startswith("multipart/form-data;")

        def getresponse(self):
            return self

        def read(self, size):
            return b'{"ok":true}'

        def close(self):
            pass

    monkeypatch.setattr(providers.http.client, "HTTPSConnection", FakeConnection)
    item = {"type": "table", "text": "test row"}
    assert providers._send_telegram("test", "123", item)
    assert not providers._send_telegram("test", "-123", item)


async def test_idle_tick_reads_once_per_owner(monkeypatch):
    store = Store()
    uid = store.create_user("test")
    for number in range(10):
        store.put(uid, "reminders", str(number), {"status": "sent", "due_at": 1})
    reads = []
    items = store.items

    def spy(*args):
        reads.append(args)
        return items(*args)

    monkeypatch.setattr(store, "items", spy)
    assert not await tick(store, [uid])
    assert reads == [(uid, "reminders")]
