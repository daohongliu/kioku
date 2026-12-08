"""Devices that may sync with this server.

A device signs in once with the Kioku password (Anki's ``hostKey`` call)
and receives a random host key, which it sends with every later request.
Only a SHA-256 hash of each key is stored, in the same SQLite file as the
web app's sessions. Removing a device in Settings deletes its key; its next
sync is refused and it asks to sign in again.

Anki clients send a username with the password. Kioku has one user, so the
username is kept only as the device's name in the list (the Kioku desktop
app sends the computer's name).
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from ..auth import Failures, check_password

# Refresh a device's "last synced" time at most this often.
TOUCH_EVERY = 60


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class Devices:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.failures = Failures()
        with self._db() as db:
            db.execute(
                """create table if not exists devices (
                    key_hash text primary key,
                    id text not null unique,
                    name text not null default '',
                    client text not null default '',
                    created integer not null,
                    last_used integer not null
                )"""
            )

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def sign_in(self, name: str, password: str, password_hash: str, client: str) -> str | None:
        """A new host key if the password is right; None otherwise.

        With no password configured (local use), any password is accepted,
        just as the web app is open to anyone who can reach it.
        """
        if password_hash and not check_password(password, password_hash):
            self.failures.add()
            return None
        key = secrets.token_hex(20)
        now = int(time.time())
        with self.lock, self._db() as db:
            db.execute(
                "insert into devices values (?, ?, ?, ?, ?, ?)",
                (_digest(key), secrets.token_hex(6), name.strip()[:100], client[:200], now, now),
            )
        return key

    def blocked(self) -> bool:
        return self.failures.blocked()

    def find(self, key: str) -> sqlite3.Row | None:
        if not key:
            return None
        with self.lock, self._db() as db:
            return db.execute("select * from devices where key_hash = ?", (_digest(key),)).fetchone()

    def touch(self, row: sqlite3.Row, client: str) -> None:
        now = int(time.time())
        if now - row["last_used"] < TOUCH_EVERY and client[:200] == row["client"]:
            return
        with self.lock, self._db() as db:
            db.execute(
                "update devices set last_used = ?, client = ? where key_hash = ?",
                (now, client[:200] or row["client"], row["key_hash"]),
            )

    def all(self) -> list[dict]:
        with self.lock, self._db() as db:
            rows = db.execute("select * from devices order by last_used desc").fetchall()
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "client": describe_client(r["client"]),
                "created": r["created"],
                "lastUsed": r["last_used"],
            }
            for r in rows
        ]

    def remove(self, device_id: str) -> bool:
        with self.lock, self._db() as db:
            return db.execute("delete from devices where id = ?", (device_id,)).rowcount > 0


def describe_client(client: str) -> str:
    """A client's version string as something readable ("Anki 26.09.5 on macOS").

    Anki sends "anki,26.09.5 (3d1d6dc0),<platform>" with ``meta`` and
    "26.09.5,3d1d6dc0,<os>" in its headers; the Kioku desktop app reports
    its platform as "kioku-<os>:<its own version>".
    """
    if not client:
        return ""
    parts = client.split(",")
    if parts[0][:1].isdigit():
        name, version = "Anki", parts[0]
    else:
        name = {"anki": "Anki", "ankidroid": "AnkiDroid", "ankimobile": "AnkiMobile"}.get(parts[0].lower(), parts[0])
        version = parts[1].split(" ")[0] if len(parts) > 1 else ""
    platform, _, detail = (parts[2] if len(parts) > 2 else "").strip().partition(":")
    if platform.lower().startswith("kioku"):
        name, platform = "Kioku", platform[5:].lstrip("-")
        version = detail.strip() or version
    platform = {
        "mac": "macOS",
        "macos": "macOS",
        "win": "Windows",
        "windows": "Windows",
        "lin": "Linux",
        "linux": "Linux",
        "android": "Android",
        "ios": "iOS",
    }.get(platform.lower(), platform)
    return " ".join(p for p in (name, version) if p) + (f" on {platform}" if platform else "")
