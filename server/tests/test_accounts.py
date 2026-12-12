import pytest

from grokboard.accounts import BindError, Store


def test_bind_device_with_code():
    s = Store()
    uid = s.create_user("alice")
    code = s.issue_bind_code("device-1", now=0)
    assert len(code) == 6 and code.isdigit()
    s.bind_device(uid, code, now=10)
    assert s.user_for_device("device-1") == uid


def test_code_is_one_time_and_expires():
    s = Store(code_ttl_s=60)
    uid = s.create_user("alice")
    code = s.issue_bind_code("device-1", now=0)
    s.bind_device(uid, code, now=1)
    with pytest.raises(BindError):
        s.bind_device(uid, code, now=2)
    late = s.issue_bind_code("device-2", now=0)
    with pytest.raises(BindError):
        s.bind_device(uid, late, now=61)


def test_isolation():
    s = Store()
    a, b = s.create_user("a"), s.create_user("b")
    s.remember(a, "name", "Ann")
    s.remember(b, "name", "Bob")
    s.add_turn(a, "user", "secret A")
    assert s.facts(a) == {"name": "Ann"}
    assert s.facts(b) == {"name": "Bob"}
    assert all("secret A" not in text for _, text in s.history(b))


def test_export_and_delete():
    s = Store()
    a = s.create_user("a")
    s.remember(a, "city", "Berlin")
    assert s.export(a)["facts"] == {"city": "Berlin"}
    s.delete_user_data(a)
    assert s.facts(a) == {}
