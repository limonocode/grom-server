"""Drills use disposable databases, synthetic keys and no network."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from grokboard.accounts import Store
from grokboard.background import tick
from tools import backup

SERVER = Path(__file__).resolve().parents[1]


@pytest.fixture
def database(tmp_path):
    vault, path = tmp_path / "vault", tmp_path / "active.sqlite"
    with closing(Store(path, master_key=b"a" * 32, key_dir=vault)) as store:
        yield store, path, vault


async def test_active_wal_to_isolated_recovery(database, tmp_path):
    live, path, vault = database
    owner = live.create_user("A", role="owner")
    erased = live.create_user("B")
    live.remember(owner, "city", "Sample Moon")
    live.remember(erased, "name", "Fictional")
    token, _ = live.login(owner)
    live.invite()
    with live.db:
        live.db.execute("INSERT INTO chat_codes VALUES('test', ?, 1000)", (owner,))
    live.bind_device(owner, live.issue_bind_code("board"))
    live.put(owner, "links", "telegram", {"chat_id": "unverified"})
    live.put(
        owner,
        "reminders",
        "r",
        {
            "text": "Check the mail",
            "channel": "inbox",
            "due_at": 1,
            "status": "pending",
        },
    )
    live.add_turn(owner, "user", "Personal note")
    assert Path(str(path) + "-wal").stat().st_size
    folder = tmp_path / "copies"
    daily = backup.daily_snapshot(path, folder, date(2026, 12, 1))
    original = daily.read_bytes()
    assert b"Sample Moon" not in original and b"Personal note" not in original
    assert daily.stat().st_mode & 0o777 == 0o600
    assert list(folder.iterdir()) == [daily]
    live.delete_user_data(erased)
    live.remember(owner, "city", "After snapshot")
    assert backup.daily_snapshot(path, folder, date(2026, 12, 1)) == daily
    assert backup.daily_snapshot(path, folder, date(2026, 12, 2)) != daily
    assert len(list(folder.iterdir())) == 2
    before = {p.name: p.read_bytes() for p in vault.iterdir()}
    target = tmp_path / "recovery.sqlite"
    backup.restore(daily, target, vault=vault, master_key=b"a" * 32)
    assert daily.read_bytes() == original
    assert live.facts(owner)["city"] == "After snapshot"
    assert live.session(token)
    assert {p.name: p.read_bytes() for p in vault.iterdir()} == before
    with closing(Store(target, master_key=b"a" * 32, key_dir=vault)) as recovered:
        assert recovered.user_ids() == [owner]
        assert recovered.facts(owner) == {"city": "Sample Moon"}
        assert recovered.history(owner) == [("user", "Personal note")]
        assert recovered.session(token) is None
        assert not recovered.devices(owner)
        assert not recovered.items(owner, "links")
        assert not recovered.db.execute("SELECT uid FROM chat_codes").fetchall()
        assert (
            recovered.db.execute("SELECT COUNT(*) FROM invitations").fetchone()[0] == 0
        )
        assert recovered.items(owner, "reminders")["r"]["status"] == "held"
        assert await tick(recovered, [owner]) == 0
        assert not recovered.items(owner, "inbox")


def test_no_overwrites_or_empty_restore(database, tmp_path):
    live, path, vault = database
    live.create_user("A")
    dest = tmp_path / "backup.sqlite"
    backup.snapshot(path, dest)
    with pytest.raises(FileExistsError):
        backup.snapshot(path, dest)
    with pytest.raises(FileExistsError):
        backup.restore(dest, path, vault=vault, master_key=b"a" * 32)
    new = tmp_path / "new.sqlite"
    with pytest.raises(ValueError):
        backup.restore(dest, new, vault=vault, master_key=b"b" * 32)
    assert not new.exists()
    other = tmp_path / "empty-vault"
    other.mkdir()
    with pytest.raises(ValueError):
        backup.restore(dest, new, vault=other, master_key=b"a" * 32)
    assert not new.exists()
    assert not list(other.iterdir())


def test_bad_files_are_never_published(tmp_path):
    source, dest = tmp_path / "db", tmp_path / "copy"
    with pytest.raises(FileNotFoundError):
        backup.snapshot(source, dest)
    assert not source.exists()
    source.write_bytes(b"corrupt")
    with pytest.raises(sqlite3.DatabaseError):
        backup.snapshot(source, dest)
    assert list(tmp_path.iterdir()) == [source]
    source.unlink()
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE unrelated(a INTEGER)")
    with pytest.raises(ValueError):
        backup.snapshot(source, dest)
    assert not dest.exists()


def test_restoration_cli(database, tmp_path):
    live, path, vault = database
    uid = live.create_user("Example")
    live.remember(uid, "likes", "running")
    dest, recovered = tmp_path / "snapshot", tmp_path / "restored"
    env = {
        "PATH": os.environ["PATH"],
        "GB_MASTER_KEY": (b"a" * 32).hex(),
        "GB_KEY_DIR": str(vault),
        "GROKBOARD_DB": str(path),
    }
    for command in [
        ["grokboard", "--backup", dest],
        ["tools.backup", "restore", dest, recovered],
        ["tools.backup", "once", path, tmp_path / "single"],
    ]:
        subprocess.run(
            [sys.executable, "-m", *command],
            cwd=SERVER,
            env=env,
            check=True,
            timeout=30,
        )
    with closing(Store(recovered, master_key=b"a" * 32, key_dir=vault)) as result:
        assert result.facts(uid)["likes"] == "running"


@pytest.mark.skipif(not shutil.which("docker"), reason="Docker CLI missing")
def test_compose_separates_snapshot_worker():
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", ""),
        "GB_MASTER_KEY": "a" * 64,
        "OTA_PUBLIC_URL": "https://voice.example.invalid",
    }
    args = ["docker", "compose", "--env-file", os.devnull, "config", "--format", "json"]
    output = subprocess.run(
        args, cwd=SERVER, env=env, check=True, capture_output=True, timeout=30
    )
    services = json.loads(output.stdout)["services"]
    db, worker = services["grokboard"], services["snapshots"]
    assert db["ports"][0]["host_ip"] == "127.0.0.1"
    assert str(db["ports"][0]["published"]) == "8765"
    assert db["environment"]["GB_KEY_DIR"] == "/vault"
    assert worker["network_mode"] == "none"
    assert not worker.get("environment")
    mounts = {v["target"]: v for v in worker["volumes"]}
    assert mounts.keys() == {"/data", "/snapshots"}
    assert mounts["/data"]["read_only"]


def test_restore_upgrades_v1_and_preserves_input(database, tmp_path):
    live, _, vault = database
    old = tmp_path / "v1.sqlite"
    with closing(sqlite3.connect(old)) as db:
        db.executescript((SERVER / "grokboard/db/001.sql").read_text())
        with db:
            db.execute(
                "INSERT INTO meta VALUES('check', ?)", (live.digest("check", "v1"),)
            )
    pristine = old.read_bytes()
    target = tmp_path / "recovery.sqlite"
    backup.restore(old, target, vault=vault, master_key=b"a" * 32)
    assert old.read_bytes() == pristine
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert not db.execute("SELECT uid FROM chat_codes").fetchall()
        assert not db.execute("SELECT realtime_seconds FROM usage").fetchall()
