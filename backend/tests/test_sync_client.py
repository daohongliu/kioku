"""The desktop app's side of syncing.

A device-mode Kioku (what the desktop app runs) signs in to a Kioku server
and keeps its own collection in step with it: changes travel both ways,
conflicts wait for the user, failures are reported and retried.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from kioku.store import Store
from kioku.sync import client as client_module
from kioku.sync.client import SignInError, SyncManager, endpoint_for

from .sync_support import KiokuHub, free_port, snapshot


@pytest.fixture
def hub(tmp_path):
    hub = KiokuHub(tmp_path / "server", seed_demo=True)
    yield hub
    hub.stop()


class Desktop:
    """A device-mode collection and its sync manager, as the desktop app runs them."""

    def __init__(self, folder: Path, seed_notes: int = 0):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self.store = Store(folder / "collection.anki2", seed_demo=False, device=True)
        with self.store.col() as col:
            for i in range(seed_notes):
                note = col.new_note(col.models.by_name("Basic"))
                note["Front"] = f"made on the desktop {i}"
                col.add_note(note, 1)
        self.sync = SyncManager(self.store, device_name="Test Mac")
        self.sync.start()

    def add_note(self, front: str) -> int:
        with self.store.col() as col:
            note = col.new_note(col.models.by_name("Basic"))
            note["Front"] = front
            col.add_note(note, 1)
        self.sync.local_change()
        return note.id

    def find(self, text: str) -> list[int]:
        with self.store.col() as col:
            return list(col.find_notes(f'"{text}"'))

    def snapshot(self):
        with self.store.col() as col:
            return snapshot(col)

    def wait_for(self, predicate, timeout: float = 20.0) -> dict:
        deadline = time.time() + timeout
        while True:
            status = self.sync.status()
            if predicate(status):
                return status
            if time.time() > deadline:
                raise AssertionError(f"timed out; status: {status}")
            time.sleep(0.05)

    def close(self) -> None:
        self.sync.stop()
        self.store.close()


def joined(hub: KiokuHub, folder: Path) -> Desktop:
    desktop = Desktop(folder)
    desktop.sync.sign_in(hub.url, "anything")
    desktop.wait_for(lambda s: s["lastSync"] and s["state"] == "idle" and not s["media"]["active"])
    return desktop


def server_snapshot(hub: KiokuHub):
    with hub.store.col() as col:
        return snapshot(col)


def web(hub: KiokuHub) -> httpx.Client:
    return httpx.Client(base_url=hub.url.rstrip("/"), timeout=60)


def test_addresses_become_sync_endpoints():
    assert endpoint_for("kioku.example.com") == "https://kioku.example.com/"
    assert endpoint_for(" https://example.com/kioku ") == "https://example.com/kioku/"
    assert endpoint_for("localhost:8000") == "http://localhost:8000/"
    assert endpoint_for("192.168.1.20:8000") == "http://192.168.1.20:8000/"
    assert endpoint_for("https://kioku.example.com/?x=1#top") == "https://kioku.example.com/"
    for bad in ("", "ftp://example.com", "https://"):
        with pytest.raises(SignInError):
            endpoint_for(bad)


def test_a_sync_shows_as_soon_as_it_is_asked_for(hub, tmp_path):
    (tmp_path / "desktop").mkdir()
    store = Store(tmp_path / "desktop" / "collection.anki2", seed_demo=False, device=True)
    # Not started, so what is asked for stays queued.
    manager = SyncManager(store, device_name="Test Mac")
    try:
        assert manager.sign_in(hub.url, "anything")["state"] == "syncing"
        status = manager.resolve("server")
        assert (status["state"], status["phase"]) == ("syncing", "download")
    finally:
        store.close()


def test_signing_in_brings_the_servers_collection(hub, tmp_path):
    desktop = joined(hub, tmp_path / "mac")
    assert desktop.snapshot() == server_snapshot(hub)
    status = desktop.sync.status()
    assert status["signedIn"] and status["pending"] is None and status["error"] is None
    assert status["server"] == hub.url
    # The key is kept where only this user can read it.
    account = tmp_path / "mac" / "sync.json"
    assert json.loads(account.read_text())["key"]
    assert account.stat().st_mode & 0o077 == 0
    devices = web(hub).get("/api/sync/devices").json()["devices"]
    assert [d["name"] for d in devices] == ["Test Mac"]
    desktop.close()


def test_changes_travel_both_ways(hub, tmp_path):
    desktop = joined(hub, tmp_path / "mac")
    desktop.add_note("written on the mac")
    desktop.wait_for(lambda s: s["pending"] == "changes")

    api = web(hub)
    basic = next(t for t in api.get("/api/notetypes").json() if t["name"] == "Basic")
    deck = api.get("/api/decks").json()["decks"][0]
    api.post("/api/notes", json={"notetypeId": basic["id"], "deckId": deck["id"], "fields": ["written on the web", ""]})

    rev = desktop.store.rev
    status = desktop.sync.request("manual", wait=30)
    assert status["state"] == "idle" and status["pending"] is None
    assert desktop.find("written on the web")
    assert api.get("/api/search", params={"text": "written on the mac"}).json()["total"] == 1
    # Pages open in the app reload what a sync changed.
    assert desktop.store.rev > rev
    desktop.close()


def test_pages_reload_only_for_changes_that_came_in(hub, tmp_path):
    desktop = joined(hub, tmp_path / "mac")
    hub_rev, mac_rev = hub.store.rev, desktop.store.rev
    desktop.add_note("sent, not received")
    desktop.sync.request("manual", wait=30)
    assert desktop.store.rev == mac_rev
    assert hub.store.rev > hub_rev

    api = web(hub)
    basic = next(t for t in api.get("/api/notetypes").json() if t["name"] == "Basic")
    deck = api.get("/api/decks").json()["decks"][0]
    api.post("/api/notes", json={"notetypeId": basic["id"], "deckId": deck["id"], "fields": ["received, not sent", ""]})
    hub_rev = hub.store.rev
    desktop.sync.request("manual", wait=30)
    assert desktop.store.rev > mac_rev
    assert hub.store.rev == hub_rev
    desktop.close()


def test_changes_sync_by_themselves_once_things_are_quiet(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(client_module, "QUIET_AFTER_CHANGE", 0.3)
    desktop = joined(hub, tmp_path / "mac")
    desktop.add_note("sent without asking")
    desktop.wait_for(lambda s: s["pending"] == "changes")
    api = web(hub)
    desktop.wait_for(lambda s: api.get("/api/search", params={"text": "sent without asking"}).json()["total"] == 1)
    assert desktop.wait_for(lambda s: s["state"] == "idle")["pending"] is None
    desktop.close()


def test_a_collection_with_its_own_notes_asks_which_copy_to_keep(hub, tmp_path):
    desktop = Desktop(tmp_path / "mac", seed_notes=2)
    desktop.sync.sign_in(hub.url, "x")
    status = desktop.wait_for(lambda s: s["state"] == "conflict")
    assert status["conflict"]["upload"] and status["conflict"]["download"]
    # Nothing else happens until the user decides.
    assert desktop.sync.request("network", wait=5)["state"] == "conflict"

    desktop.sync.resolve("server")
    desktop.wait_for(lambda s: s["state"] == "idle" and s["lastSync"] and not s["media"]["active"])
    assert desktop.snapshot() == server_snapshot(hub)
    assert not desktop.find("made on the desktop")
    # This computer's notes are in the backup made before they were replaced.
    assert list((tmp_path / "mac" / "backups").glob("*.colpkg"))
    desktop.close()


def test_keeping_this_computers_copy_replaces_the_servers(hub, tmp_path):
    desktop = Desktop(tmp_path / "mac", seed_notes=3)
    desktop.sync.sign_in(hub.url, "x")
    desktop.wait_for(lambda s: s["state"] == "conflict")
    desktop.sync.resolve("local")
    desktop.wait_for(lambda s: s["state"] == "idle" and s["lastSync"])
    assert web(hub).get("/api/search", params={"text": "made on the desktop"}).json()["total"] == 3
    assert desktop.snapshot() == server_snapshot(hub)
    desktop.close()


@pytest.fixture
def locked_hub(tmp_path, monkeypatch):
    salt = "00" * 16
    digest = hashlib.scrypt(b"open sesame", salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    monkeypatch.setenv("KIOKU_PASSWORD_HASH", f"scrypt${2**14}$8$1${salt}${digest}")
    hub = KiokuHub(tmp_path / "server", seed_demo=True)
    yield hub
    hub.stop()


def test_signing_in_explains_what_went_wrong(locked_hub, tmp_path, monkeypatch):
    desktop = Desktop(tmp_path / "mac")
    with pytest.raises(SignInError, match="password is not right"):
        desktop.sync.sign_in(locked_hub.url, "wrong")
    port = free_port()
    with pytest.raises(SignInError, match=f"Can't reach 127.0.0.1:{port}"):
        desktop.sync.sign_in(f"http://127.0.0.1:{port}", "open sesame")
    monkeypatch.setenv("KIOKU_SYNC", "0")
    with pytest.raises(SignInError, match="does not accept syncs"):
        desktop.sync.sign_in(locked_hub.url, "open sesame")
    monkeypatch.delenv("KIOKU_SYNC")
    desktop.sync.sign_in(locked_hub.url, "open sesame")
    assert desktop.wait_for(lambda s: s["lastSync"])["signedIn"]
    desktop.close()


def test_a_device_removed_on_the_server_is_signed_out(hub, tmp_path):
    desktop = joined(hub, tmp_path / "mac")
    api = web(hub)
    (device,) = api.get("/api/sync/devices").json()["devices"]
    api.delete(f"/api/sync/devices/{device['id']}")
    status = desktop.sync.request("manual", wait=30)
    assert status["state"] == "signedOut" and not status["signedIn"]
    assert "Sign in again" in status["error"]
    desktop.close()


def test_offline_syncs_are_retried(hub, tmp_path):
    desktop = joined(hub, tmp_path / "mac")
    desktop.add_note("written offline")
    desktop.sync.account.save(server=f"http://127.0.0.1:{free_port()}/")
    status = desktop.sync.request("manual", wait=30)
    assert status["state"] == "offline" and status["pending"] == "changes"
    assert status["retryAt"] > time.time()
    assert "Can't reach" in status["error"]

    desktop.sync.account.save(server=hub.url)
    status = desktop.sync.request("network", wait=30)
    assert status["state"] == "idle" and status["error"] is None and status["retryAt"] is None
    assert web(hub).get("/api/search", params={"text": "written offline"}).json()["total"] == 1
    desktop.close()


def test_signing_out_keeps_the_collection(hub, tmp_path):
    desktop = joined(hub, tmp_path / "mac")
    notes = len(desktop.snapshot()["notes"])
    status = desktop.sync.sign_out()
    assert status["state"] == "signedOut" and status["server"] == hub.url
    assert len(desktop.snapshot()["notes"]) == notes
    # Signing in again picks up where it left off: no full sync.
    desktop.sync.sign_in(hub.url, "x")
    assert desktop.wait_for(lambda s: s["state"] in ("idle", "conflict"))["state"] == "idle"
    desktop.close()


# ------------------------------------------------- the desktop app's backend


def _start_backend(data: Path, token: str) -> tuple[subprocess.Popen, int]:
    env = dict(os.environ, KIOKU_DESKTOP_TOKEN=token, KIOKU_DEVICE_NAME="Test Mac")
    proc = subprocess.Popen(
        [sys.executable, "-m", "kioku", "desktop", "--data-dir", str(data), "--watch-stdin"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env,
    )
    line = proc.stdout.readline()
    ready = json.loads(line)
    assert ready["ready"]
    return proc, ready["port"]


def test_the_desktop_backend(hub, tmp_path):
    proc, port = _start_backend(tmp_path / "data", "s3cret")
    base = f"http://127.0.0.1:{port}"
    app = httpx.Client(base_url=base, headers={"X-Kioku-Token": "s3cret"}, timeout=60)
    try:
        # Only the app gets in.
        assert httpx.get(base + "/api/sync/status").status_code == 403
        assert httpx.get(base + "/api/sync/status", headers={"X-Kioku-Token": "nope"}).status_code == 403
        assert (
            httpx.get(base + "/api/sync/status", headers={"X-Kioku-Token": "s3cret", "Host": "evil.example"}).status_code
            == 403
        )

        status = app.get("/api/sync/status").json()
        assert status["mode"] == "device" and status["state"] == "signedOut"
        # A new desktop collection starts empty.
        assert app.get("/api/search", params={"text": ""}).json()["total"] == 0

        r = app.post("/api/sync/login", json={"server": hub.url, "password": "x"})
        assert r.status_code == 200, r.text
        deadline = time.time() + 30
        while not (status := app.get("/api/sync/status").json())["lastSync"]:
            assert time.time() < deadline, status
            time.sleep(0.1)
        server_decks = web(hub).get("/api/decks").json()
        assert app.get("/api/decks").json() == server_decks

        # A change made through the app is noticed and sent.
        basic = next(t for t in app.get("/api/notetypes").json() if t["name"] == "Basic")
        deck = server_decks["decks"][0]
        app.post("/api/notes", json={"notetypeId": basic["id"], "deckId": deck["id"], "fields": ["from the app", ""]})
        assert app.get("/api/sync/status").json()["pending"] == "changes"
        status = app.post("/api/sync/now", json={"reason": "quit", "wait": 30}).json()
        assert status["pending"] is None
        assert web(hub).get("/api/search", params={"text": "from the app"}).json()["total"] == 1

        (device,) = web(hub).get("/api/sync/devices").json()["devices"]
        assert device["name"] == "Test Mac"
        assert device["client"].startswith("Kioku ")
    finally:
        proc.stdin.close()
        assert proc.wait(timeout=30) == 0
    assert (tmp_path / "data" / "collection.anki2").exists()
