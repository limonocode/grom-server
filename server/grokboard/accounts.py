"""Single-process store. User key envelopes live outside SQLite and its backups."""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class BindError(ValueError):
    pass


def _seal(key, label, value):
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(
        nonce, json.dumps(value).encode(), label.encode()
    )


def _open(key, label, value):
    return json.loads(AESGCM(key).decrypt(value[:12], value[12:], label.encode()))


def _lookup(dek, kind, key):
    # Only the owner-specific equality index is stored outside the encrypted record.
    index_key = hmac.digest(dek, b"grokboard-record-index-v3", "sha256")
    return hmac.digest(index_key, json.dumps([kind, key]).encode(), "sha256")


def _record(dek, kind, key, value):
    lookup = _lookup(dek, kind, key)
    label = json.dumps(["record", kind, lookup.hex()])
    return lookup, _seal(dek, label, [key, value])


class Store:
    def __init__(self, path=":memory:", code_ttl_s=300, *, master_key=b"", key_dir=""):
        self.code_ttl_s = code_ttl_s
        self.vault = (
            None if path == ":memory:" else Path(key_dir or str(path) + ".keys")
        )
        if self.vault and len(master_key) != 32:
            raise ValueError("Persistent store needs a 32-byte key")
        self.master = master_key or secrets.token_bytes(32)
        self._keys = {}
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=5000")
        try:
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                if self.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table'"
                ).fetchone():
                    raise ValueError(
                        "Refusing legacy schema. Import into a new database first."
                    )
                self.db.executescript(
                    (Path(__file__).parent / "db/001.sql").read_text()
                )
                with self.db:
                    self.db.execute(
                        "INSERT INTO meta VALUES('check',?)",
                        (self.digest("check", "v1"),),
                    )
            elif version not in (1, 2, 3) or self.db.execute(
                "SELECT value FROM meta WHERE name='check'"
            ).fetchone()[0] != self.digest("check", "v1"):
                raise ValueError("Wrong master key or schema version")
            if version < 2:
                self.db.executescript(
                    (Path(__file__).parent / "db/002.sql").read_text()
                )
            if version < 3:
                self._migrate_records()
            if self.vault:
                self.vault.mkdir(mode=0o700, parents=True, exist_ok=True)
                self.db.execute("PRAGMA journal_mode=WAL")
        except Exception:
            self.db.close()
            raise

    def _migrate_records(self):
        # A missing key or invalid ciphertext rolls back the full table replacement.
        self.db.execute("PRAGMA secure_delete=ON")
        with self.db:
            self.db.executescript((Path(__file__).parent / "db/003.sql").read_text())
            cursor = self.db.execute(
                "SELECT uid,kind,name,value FROM old_records ORDER BY rowid"
            )
            for uid, kind, key, ciphertext in cursor:
                dek = self._key(uid)
                value = _open(dek, json.dumps([kind, key]), ciphertext)
                self.db.execute(
                    "INSERT INTO records VALUES (?,?,?,?)",
                    (uid, kind, *_record(dek, kind, key, value)),
                )
            self.db.execute("DROP TABLE old_records")
            self.db.execute("PRAGMA user_version=3")
        # Clear obsolete WAL pages containing the former plaintext identifiers.
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()

    def digest(self, scope, value):
        return hmac.new(
            self.master, (scope + "\0" + value).encode(), hashlib.sha256
        ).hexdigest()

    def close(self):
        self._keys.clear()
        self.db.close()

    def backup(self, destination):
        path = Path(destination)
        with path.open("xb"):
            path.chmod(0o600)
        target = sqlite3.connect(path)
        try:
            self.db.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Invalid backup")
        finally:
            target.close()

    def _key(self, uid):
        row = self.db.execute("SELECT key_ref FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            raise PermissionError("Unknown account")
        ref = row[0]
        if not self.vault:
            return self._keys[ref]
        try:
            envelope = (self.vault / ref).read_bytes()
        except FileNotFoundError:
            raise PermissionError("Account key unavailable") from None
        return bytes.fromhex(_open(self.master, ref, envelope))

    def user_ids(self):
        return [r[0] for r in self.db.execute("SELECT id FROM users")]

    def create_user(self, name, *, role="user", password=None, invite=None):
        ref = secrets.token_hex(24)
        key = secrets.token_bytes(32)
        with self.db:
            if invite is not None:
                row = self.db.execute(
                    "DELETE FROM invitations WHERE digest=? AND expires>? RETURNING role",
                    (self.digest("invite", invite), time.time()),
                ).fetchone()
                if not row:
                    raise PermissionError("Invalid invitation")
                role = row[0]
            uid = self.db.execute(
                "INSERT INTO users(name,role,password,key_ref,created) VALUES(?,?,?,?,?)",
                (name, role, password, ref, time.time()),
            ).lastrowid
            if self.vault:
                with os.fdopen(
                    os.open(
                        self.vault / ref, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                    ),
                    "wb",
                ) as f:
                    f.write(_seal(self.master, ref, key.hex()))
                    f.flush()
                    os.fsync(f.fileno())
            else:
                self._keys[ref] = key
        return uid

    def invite(self, role="user", ttl=86400):
        code = secrets.token_urlsafe(24)
        with self.db:
            self.db.execute("DELETE FROM invitations WHERE expires<=?", (time.time(),))
            self.db.execute(
                "INSERT INTO invitations VALUES(?,?,?)",
                (self.digest("invite", code), role, time.time() + ttl),
            )
        return code

    def login(self, uid):
        session = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        with self.db:
            self.db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
            self.db.execute(
                "INSERT INTO sessions VALUES(?,?,?,?)",
                (self.digest("session", session), uid, csrf, time.time() + 43200),
            )
        return session, csrf

    def session(self, token):
        return self.db.execute(
            "SELECT users.id AS uid,users.name,users.role,s.csrf FROM sessions s JOIN users ON users.id=s.uid WHERE digest=? AND expires>?",
            (self.digest("session", token), time.time()),
        ).fetchone()

    def issue_bind_code(self, device_id, now=None, *, client_id=""):
        now = time.time() if now is None else now
        device = self.digest("device", device_id)
        client = self.digest("client", client_id)
        with self.db:
            self.db.execute("DELETE FROM codes WHERE expires<=?", (now,))
            if self.db.execute(
                "SELECT 1 FROM devices WHERE id=?", (device,)
            ).fetchone():
                raise BindError("Already bound")
            row = self.db.execute(
                "SELECT code,client FROM codes WHERE device=?", (device,)
            ).fetchone()
            if row:
                if client != row["client"]:
                    raise BindError("Pending activation")
                return _open(self.master, device, row["code"])
            for _ in range(10):
                code = f"{secrets.randbelow(10**6):06d}"
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO codes VALUES(?,?,?,?,?)",
                    (
                        self.digest("code", code),
                        _seal(self.master, device, code),
                        device,
                        client,
                        now + self.code_ttl_s,
                    ),
                )
                if cur.rowcount:
                    return code
            raise BindError("Try again later")

    def bind_device(self, user_id, code, now=None):
        now = time.time() if now is None else now
        with self.db:
            row = self.db.execute(
                "DELETE FROM codes WHERE digest=? AND expires>? RETURNING device,client",
                (self.digest("code", code), now),
            ).fetchone()
            if not row:
                raise BindError("Invalid or expired code")
            device = row["device"]
            self.db.execute(
                "INSERT INTO devices(id,uid,client,settings,claim_until) VALUES(?,?,?,?,?)",
                (
                    device,
                    user_id,
                    row["client"],
                    _seal(self._key(user_id), device, {}),
                    now + 300,
                ),
            )
        return device

    def user_for_device(self, device_id):
        row = self.db.execute(
            "SELECT uid FROM devices WHERE id=?", (self.digest("device", device_id),)
        ).fetchone()
        return row[0] if row else None

    def lookup(self, device_id, client_id):
        return self.db.execute(
            "SELECT * FROM devices WHERE id=? AND client=?",
            (self.digest("device", device_id), self.digest("client", client_id)),
        ).fetchone()

    def claim(self, device_id, client_id):
        # Never disclose a previously issued token on a later unauthenticated OTA poll.
        token = secrets.token_urlsafe(32)
        with self.db:
            result = self.db.execute(
                "UPDATE devices SET token=? WHERE id=? AND client=? AND token IS NULL AND claim_until>?",
                (
                    self.digest("token", token),
                    self.digest("device", device_id),
                    self.digest("client", client_id),
                    time.time(),
                ),
            )
        return token if result.rowcount else None

    def authenticate(self, device, client, token):
        row = self.lookup(device, client)
        if (
            not row
            or not token
            or not hmac.compare_digest(row["token"] or "", self.digest("token", token))
        ):
            raise PermissionError("Invalid device credentials")
        return row["uid"], row["id"]

    def devices(self, uid):
        return [
            {**dict(r), "settings": _open(self._key(uid), r["id"], r["settings"])}
            for r in self.db.execute(
                "SELECT id,settings,status,last_seen FROM devices WHERE uid=?", (uid,)
            )
        ]

    def get_settings(self, user_id, device_id):
        row = self.db.execute(
            "SELECT settings FROM devices WHERE uid=? AND id=?", (user_id, device_id)
        ).fetchone()
        if not row:
            raise PermissionError("Unknown device")
        return _open(self._key(user_id), device_id, row[0])

    def set_settings(self, user_id, device_id, data):
        value = {**self.get_settings(user_id, device_id), **data}
        with self.db:
            self.db.execute(
                "UPDATE devices SET settings=?,status='pending' WHERE uid=? AND id=?",
                (_seal(self._key(user_id), device_id, value), user_id, device_id),
            )
        return value

    def revoke(self, uid, device):
        with self.db:
            return (
                self.db.execute(
                    "DELETE FROM devices WHERE id=? AND uid=?", (device, uid)
                ).rowcount
                == 1
            )

    def put(self, user_id, kind, key, value):
        lookup, ciphertext = _record(self._key(user_id), kind, key, value)
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO records VALUES(?,?,?,?)",
                (user_id, kind, lookup, ciphertext),
            )

    def items(self, user_id, kind):
        rows = self.db.execute(
            "SELECT lookup,value FROM records WHERE uid=? AND kind=? ORDER BY rowid",
            (user_id, kind),
        ).fetchall()
        if not rows:
            return {}
        dek = self._key(user_id)
        result = {}
        for lookup, ciphertext in rows:
            label = json.dumps(["record", kind, lookup.hex()])
            key, value = _open(dek, label, ciphertext)
            result[key] = value
        return result

    def remove(self, user_id, kind, key):
        lookup = _lookup(self._key(user_id), kind, key)
        with self.db:
            self.db.execute(
                "DELETE FROM records WHERE uid=? AND kind=? AND lookup=?",
                (user_id, kind, lookup),
            )

    def remember(self, user_id, key, value):
        self.put(user_id, "facts", key, value)

    def facts(self, user_id):
        return self.items(user_id, "facts")

    def forget(self, user_id, key=None):
        if key is not None:
            self.remove(user_id, "facts", key)
        else:
            with self.db:
                self.db.execute(
                    "DELETE FROM records WHERE uid=? AND kind='facts'", (user_id,)
                )

    def add_turn(self, user_id, role, text):
        with self.db:
            self.db.execute(
                "INSERT INTO history(uid,ts,role,body) VALUES(?,?,?,?)",
                (user_id, time.time(), role, _seal(self._key(user_id), role, text)),
            )

    def history(self, user_id, limit=20, *, days=90):
        rows = self.db.execute(
            "SELECT role,body FROM history WHERE uid=? AND ts>=? ORDER BY id DESC LIMIT ?",
            (user_id, time.time() - min(90, days) * 86400, limit),
        ).fetchall()
        if not rows:
            return []
        key = self._key(user_id)
        return [(r[0], _open(key, r[0], r[1])) for r in reversed(rows)]

    def usage(self, uid):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT device,started,seconds,backend,reason,realtime_seconds FROM usage WHERE uid=? ORDER BY started DESC",
                (uid,),
            )
        ]

    def export(self, user_id):
        kinds = [
            r[0]
            for r in self.db.execute(
                "SELECT DISTINCT kind FROM records WHERE uid=?", (user_id,)
            )
        ]
        return {
            "facts": self.facts(user_id),
            "history": self.history(user_id, 10**6),
            "devices": self.devices(user_id),
            "usage": self.usage(user_id),
            **{
                k: self.items(user_id, k)
                for k in kinds
                if k not in {"credentials", "secrets"}
            },
        }

    def delete_user_data(self, user_id):
        row = self.db.execute(
            "SELECT key_ref FROM users WHERE id=?", (user_id,)
        ).fetchone()
        if row:
            with self.db:
                self.db.execute("DELETE FROM users WHERE id=?", (user_id,))
                if self.vault:
                    (self.vault / row[0]).unlink(missing_ok=True)
                else:
                    self._keys.pop(row[0], None)
