"""Consistent snapshots of the application database, independent of the key vault."""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path


def _check(db):
    if db.execute("PRAGMA user_version").fetchone()[0] not in (1, 2, 3):
        raise ValueError("Unexpected database version")
    if not db.execute("SELECT value FROM meta WHERE name='check'").fetchone():
        raise ValueError("Missing database marker")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Database integrity check failed")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Database foreign key check failed")


def _reader(path, *, standalone=False):
    if not path.is_file() or path.is_symlink():
        raise FileNotFoundError("Expected a regular database file")
    options = "?mode=ro"
    if standalone:
        if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
            raise ValueError("Expected a closed, self-contained snapshot")
        options += "&immutable=1"
    return sqlite3.connect(path.resolve().as_uri() + options, uri=True, timeout=5)


@contextmanager
def _copy(source, destination, *, standalone=False):
    """Write a private staging file. Publish only verified data, without replacement."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        path = Path(temp) / "staging.sqlite"
        path.touch(mode=0o600)
        with (
            closing(_reader(source, standalone=standalone)) as src,
            closing(sqlite3.connect(path)) as db,
        ):
            src.backup(db, pages=128)
            _check(db)
        yield path
        # A restore opens the copy in WAL mode. Collapse it to one portable file.
        with closing(sqlite3.connect(path)) as db:
            if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise ValueError("Snapshot requires side files")
            _check(db)
        with path.open("rb") as f:
            os.fsync(f.fileno())
        os.link(path, destination)
        directory = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def snapshot(source: Path, destination: Path):
    with _copy(source, destination):
        pass


def daily_snapshot(source: Path, folder: Path, day: date):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / f"grokboard-{day.isoformat()}.sqlite"
    if path.exists():
        with closing(_reader(path, standalone=True)) as db:
            _check(db)
    else:
        snapshot(source, path)
    return path


def _exclude_erased_accounts(stage, vault):
    # Older snapshots require their record keys at migration time. Filter only
    # the isolated copy. Never call deletion methods against the current vault.
    with closing(sqlite3.connect(stage)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        users = db.execute("SELECT id,key_ref FROM users").fetchall()
        for uid, ref in users:
            if not re.fullmatch(r"[a-f0-9]{48}", ref) or (vault / ref).is_symlink():
                raise ValueError("Invalid key reference")
            if not (vault / ref).is_file():
                db.execute("DELETE FROM users WHERE id=?", (uid,))
        if users and not db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise ValueError("No matching account keys")


def restore(source: Path, destination: Path, *, vault: Path, master_key: bytes):
    """Prepare an isolated recovery copy. Never create or restore any user keys."""
    from grokboard.accounts import Store

    if not vault.is_dir() or vault.is_symlink():
        raise ValueError("Expected the current key vault")
    with _copy(source, destination, standalone=True) as stage:
        _exclude_erased_accounts(stage, vault)
        with closing(Store(stage, master_key=master_key, key_dir=vault)) as store:
            db = store.db
            with db:
                db.execute("DELETE FROM sessions")
                db.execute("DELETE FROM invitations")
                db.execute("DELETE FROM codes")
                db.execute("DELETE FROM chat_codes")
                db.execute("DELETE FROM devices")
                db.execute(
                    "DELETE FROM records WHERE kind IN ('links','telegram_link')"
                )
            for uid in store.user_ids():
                # Authenticate even accounts with no reminders.
                store._key(uid)
                for key, item in store.items(uid, "reminders").items():
                    if item.get("status", "pending") == "pending":
                        store.put(uid, "reminders", key, {**item, "status": "held"})
