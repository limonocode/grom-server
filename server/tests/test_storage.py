import json
import os
import sqlite3
from contextlib import closing

import pytest

from grokboard.accounts import BindError, Store
from grokboard.config import Config


def test_mock_has_no_external_access_or_secret_output(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "do-not-print")
    c = Config.from_env()
    assert c.backend == "mock" and not c.xai_api_key and "do-not-print" not in repr(c)
    with pytest.raises(ValueError):
        Config(mock_url="ws://example.org")
    with pytest.raises(ValueError):
        Config(backend="live")
    with pytest.raises(ValueError):
        Config(db_path="persistent.db")


def test_owned_binding_and_retry():
    s = Store()
    u, other = s.create_user("A"), s.create_user("B")
    code = s.issue_bind_code("board", now=10)
    assert s.issue_bind_code("board", now=40) == code
    ident = s.bind_device(u, code, now=41)
    with pytest.raises(BindError):
        s.issue_bind_code("board", now=42)
    with pytest.raises(BindError):
        s.bind_device(other, code, now=42)
    with pytest.raises(PermissionError):
        s.set_settings(other, ident, {"voice": "sal"})
    s.set_settings(u, ident, {"voice": "sal"})
    assert s.get_settings(u, ident)["voice"] == "sal"
    assert s.revoke(u, ident)
    assert s.user_for_device("board") is None
    with pytest.raises(BindError):
        s.bind_device(other, s.issue_bind_code("board", now=50), now=350)


def test_persistence_isolation_and_key_erasure(tmp_path):
    p, backup = tmp_path / "store.db", tmp_path / "old.db"
    secret = os.urandom(32)
    s = Store(str(p), master_key=secret)
    a, b = s.create_user("Owner"), s.create_user("Guest")
    s.remember(a, "name", "a-private-detail")
    s.add_turn(a, "user", "a-private-detail")
    s.put(a, "notes", "example", {"text": "a-private-detail"})
    s.put(b, "notes", "example", {"text": "b-private-detail"})
    assert s.items(b, "notes")["example"]["text"] == "b-private-detail"
    s.backup(backup)
    assert b"private-detail" not in backup.read_bytes()
    s.close()
    with pytest.raises(ValueError):
        Store(str(p), master_key=os.urandom(32))
    s = Store(str(p), master_key=secret)
    assert s.facts(a)["name"] == "a-private-detail"
    s.delete_user_data(a)
    s.close()
    old = Store(str(backup), master_key=secret, key_dir=str(p) + ".keys")
    with pytest.raises(PermissionError):
        old.facts(a)
    assert old.items(b, "notes")["example"]["text"] == "b-private-detail"


def test_legacy_requires_explicit_migration(tmp_path):
    path = tmp_path / "v0.db"
    sqlite3.connect(path).execute(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)"
    )
    with pytest.raises(ValueError, match="legacy"):
        Store(str(path), master_key=os.urandom(32))


def test_personal_labels_are_private_and_owner_specific(tmp_path):
    p, backup = tmp_path / "store.db", tmp_path / "copy.db"
    secret = os.urandom(32)
    store = Store(p, master_key=secret)
    first, second = store.create_user("A"), store.create_user("B")
    label = "private-identifier-123"
    store.remember(first, label, "a")
    store.remember(second, label, "b")
    store.put(first, "notes", label, {"text": "note"})
    store.backup(backup)
    assert label.encode() not in backup.read_bytes()
    indices = store.db.execute("SELECT lookup FROM records").fetchall()
    assert len({row[0] for row in indices}) == 3
    store.close()
    with closing(Store(p, master_key=secret)) as reopened:
        assert reopened.facts(first) == {label: "a"}
        assert reopened.facts(second) == {label: "b"}
        reopened.forget(first, label)
        assert reopened.facts(first) == {}
        assert reopened.items(first, "notes")[label] == {"text": "note"}


def test_migration_of_private_labels_is_atomic_and_restorable(tmp_path):
    from grokboard.accounts import _seal
    from tools.backup import restore

    path, vault = tmp_path / "before.db", tmp_path / "vault"
    key = os.urandom(32)
    old = Store(path, master_key=key, key_dir=vault)
    a, b = old.create_user("A"), old.create_user("B")
    old.db.execute("DROP TABLE records")
    old.db.execute(
        "CREATE TABLE records(uid INTEGER REFERENCES users(id) ON DELETE CASCADE,kind TEXT,name TEXT,value BLOB NOT NULL,PRIMARY KEY(uid,kind,name))"
    )
    old.db.execute("PRAGMA user_version=2")
    label = "private-legacy-label"
    with old.db:
        for uid, kind, value in [
            (a, "facts", "visible"),
            (a, "notes", {"text": "hello"}),
            (b, "facts", "erased"),
        ]:
            old.db.execute(
                "INSERT INTO records VALUES (?,?,?,?)",
                (
                    uid,
                    kind,
                    label,
                    _seal(old._key(uid), json.dumps([kind, label]), value),
                ),
            )
    old.backup(tmp_path / "snapshot.db")
    ref = old.db.execute("SELECT key_ref FROM users WHERE id=?", (b,)).fetchone()[0]
    old.close()
    saved = vault / ref
    saved.rename(tmp_path / "offline")
    with pytest.raises(PermissionError):
        Store(path, master_key=key, key_dir=vault)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert (
            db.execute(
                "SELECT COUNT(*) FROM records WHERE name=?", (label,)
            ).fetchone()[0]
            == 3
        )
    recovered = tmp_path / "restored.db"
    restore(tmp_path / "snapshot.db", recovered, vault=vault, master_key=key)
    with closing(Store(recovered, master_key=key, key_dir=vault)) as restored:
        assert restored.user_ids() == [a]
        assert restored.facts(a) == {label: "visible"}
    (tmp_path / "offline").rename(saved)
    with closing(Store(path, master_key=key, key_dir=vault)) as current:
        assert current.db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert current.facts(a) == {label: "visible"}
        assert current.facts(b) == {label: "erased"}
        assert current.items(a, "notes") == {label: {"text": "hello"}}
        current.backup(tmp_path / "after.db")
    for p in (path, recovered, tmp_path / "after.db"):
        assert label.encode() not in p.read_bytes()
