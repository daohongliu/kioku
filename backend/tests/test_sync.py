"""Syncing devices with Kioku's server: what is particular to Kioku.

(That the protocol itself behaves like Anki's server is checked request by
request in test_sync_parity.py.)
"""

from __future__ import annotations

import base64
import json
import threading
import time

import httpx
import pytest
import zstandard
from anki.errors import SyncError

from kioku import store as store_module
from kioku.store import hub_db_path

from .sync_support import Device, KiokuHub, media_files, snapshot

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture
def hub(tmp_path):
    hub = KiokuHub(tmp_path / "server", seed_demo=True)
    yield hub
    hub.stop()


def api(hub: KiokuHub) -> httpx.Client:
    return httpx.Client(base_url=hub.url.rstrip("/"), timeout=60)


def joined(hub, tmp_path, name="laptop") -> Device:
    device = Device(tmp_path / name, hub.url, name=name)
    device.login()
    assert device.sync() == "FULL_DOWNLOAD:download"
    return device


def test_a_new_device_gets_the_whole_collection(hub, tmp_path):
    with hub.store.col() as col:
        before = snapshot(col)
    device = joined(hub, tmp_path)
    assert hub.store.hub and hub_db_path(hub.path).exists()
    with hub.store.col() as col:
        # Nothing on the server was left marked "not yet sent".
        assert col.db.scalar("select count() from cards where usn = -1") == 0
        server = snapshot(col)
    assert snapshot(device.col) == server
    # Only the sequence numbers moved.
    assert len(server["notes"]) == len(before["notes"])
    device.close()


def test_web_edits_and_device_edits_meet(hub, tmp_path):
    device = joined(hub, tmp_path)
    web = api(hub)
    basic = next(t for t in web.get("/api/notetypes").json() if t["name"] == "Basic")
    deck = web.get("/api/decks").json()["decks"][0]
    nid = web.post(
        "/api/notes", json={"notetypeId": basic["id"], "deckId": deck["id"], "fields": ["from the web", "x"]}
    ).json()["noteId"]

    note = device.col.new_note(device.col.models.by_name("Basic"))
    note["Front"], note["Back"] = "from the laptop", "y"
    device.col.add_note(note, 1)
    rev = hub.store.rev
    device.sync()

    assert device.col.find_notes('"from the web"') == [nid]
    found = web.get("/api/search", params={"text": "from the laptop"}).json()
    assert found["total"] == 1
    assert hub.store.rev > rev  # open pages are told to reload
    with hub.store.col() as col:
        assert snapshot(device.col) == snapshot(col)
    device.close()


def test_reviews_on_the_web_reach_the_device(hub, tmp_path):
    device = joined(hub, tmp_path)
    web = api(hub)
    deck = next(d for d in web.get("/api/decks").json()["decks"] if d["new"] > 0)
    card = web.get(f"/api/review/{deck['id']}/next").json()["card"]
    web.post(f"/api/review/{deck['id']}/answer", json={"cardId": card["id"], "rating": 3, "ms": 3000})
    device.sync()
    assert device.col.db.scalar("select count() from revlog where cid = ?", card["id"]) == 1
    assert device.col.get_card(card["id"]).reps == 1
    device.close()


def test_edits_made_before_the_first_device_are_not_lost(hub, tmp_path):
    # Before any device syncs, the server stamps changes the way Anki does
    # on a device (-1). They must still reach the first device.
    assert not hub.store.hub
    web = api(hub)
    basic = next(t for t in web.get("/api/notetypes").json() if t["name"] == "Basic")
    deck = web.get("/api/decks").json()["decks"][0]
    web.post("/api/notes", json={"notetypeId": basic["id"], "deckId": deck["id"], "fields": ["early", "x"]})
    device = joined(hub, tmp_path)
    assert device.col.find_notes('"early"')
    second = joined(hub, tmp_path, name="phone")
    assert second.col.find_notes('"early"')
    device.close()
    second.close()


def test_two_devices_exchange_through_the_server(hub, tmp_path):
    a = joined(hub, tmp_path, "a")
    b = joined(hub, tmp_path, "b")
    note = a.col.new_note(a.col.models.by_name("Basic"))
    note["Front"] = "written on a"
    a.col.add_note(note, 1)
    a.sync()
    b.sync()
    assert b.col.find_notes('"written on a"')
    b.col.remove_notes(b.col.find_notes('"written on a"'))
    b.sync()
    a.sync()
    assert not a.col.find_notes('"written on a"')
    with hub.store.col() as col:
        assert not col.find_notes('"written on a"')
    a.close()
    b.close()


def test_media_from_the_web_and_from_devices(hub, tmp_path):
    device = joined(hub, tmp_path)
    web = api(hub)
    stored = web.post("/api/media", files={"file": ("diagram.png", PNG, "image/png")}).json()["filename"]
    device.sync()
    folder = device.path.with_name("collection.media")
    assert (folder / stored).read_bytes() == PNG

    (folder / "from-device.txt").write_bytes(b"hello")
    device.col.media.write_data("second.txt", b"world")
    # Media changes alone do not change the collection, so the device's
    # own media sync picks them up.
    device.col.sync_media(device.auth)
    device.wait_for_media()
    assert web.get("/api/media/from-device.txt").content == b"hello"
    assert media_files(hub.media_folder()) == media_files(folder)

    # A file removed on the server disappears from devices too.
    (hub.media_folder() / stored).unlink()
    device.col.sync_media(device.auth)
    device.wait_for_media()
    assert not (folder / stored).exists()
    device.close()


def test_a_full_upload_replaces_the_server_collection(hub, tmp_path):
    device = joined(hub, tmp_path)
    nt = device.col.models.by_name("Basic")
    device.col.models.add_field(nt, device.col.models.new_field("Extra"))
    device.col.models.update_dict(nt)
    note = device.col.new_note(nt)
    note["Front"] = "after the schema change"
    device.col.add_note(note, 1)
    assert device.sync(prefer="upload") == "FULL_SYNC:upload"
    web = api(hub)
    fields = next(t for t in web.get("/api/notetypes").json() if t["name"] == "Basic")["fields"]
    assert len(fields) == 3
    assert web.get("/api/search", params={"text": "after the schema change"}).json()["total"] == 1
    # Another device must now take the server's copy.
    other = Device(tmp_path / "other", hub.url, name="other")
    other.login()
    assert other.sync() == "FULL_DOWNLOAD:download"
    device.close()
    other.close()


# ------------------------------------------------------------------ sign-in


@pytest.fixture
def locked_hub(tmp_path, monkeypatch):
    from kioku.auth import check_password  # noqa: F401  (the hash below is checked by it)

    salt = "00" * 16
    import hashlib

    digest = hashlib.scrypt(b"open sesame", salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    monkeypatch.setenv("KIOKU_PASSWORD_HASH", f"scrypt${2**14}$8$1${salt}${digest}")
    hub = KiokuHub(tmp_path / "server", seed_demo=True)
    yield hub
    hub.stop()


def test_devices_sign_in_with_the_password_and_can_be_removed(locked_hub, tmp_path):
    hub = locked_hub
    device = Device(tmp_path / "laptop", hub.url, name="Kioku on laptop")
    with pytest.raises(SyncError):
        device.login("wrong")
    device.login("open sesame")
    device.sync()

    # Sync requests do not need the web app's cookie, but the device list does.
    web = api(hub)
    assert web.get("/api/sync/devices", headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 401
    listing = web.get("/api/sync/devices").json()
    assert listing["enabled"] and listing["hub"]
    (entry,) = listing["devices"]
    assert entry["name"] == "Kioku on laptop"
    assert entry["client"].startswith("Anki 2")

    assert web.delete(f"/api/sync/devices/{entry['id']}").json() == {"ok": True}
    with pytest.raises(SyncError) as err:
        device.sync()
    assert "auth" in str(err.value.kind).lower() or "403" in str(err.value)
    device.close()


def test_unknown_host_keys_are_refused(hub):
    r = httpx.post(
        hub.url + "sync/meta",
        headers={"anki-sync": json.dumps({"v": 11, "k": "nope", "c": "test", "s": ""})},
        content=zstandard.ZstdCompressor().compress(b'{"v": 11, "cv": "test"}'),
    )
    assert r.status_code == 403


# ------------------------------------------------- web requests during a sync


class RawDevice:
    """Speaks the protocol by hand, to stop halfway through a sync."""

    def __init__(self, hub: KiokuHub, name="raw"):
        self.url = hub.url
        self.key = ""
        self.session = "s1"
        self.key = self.call("hostKey", {"u": name, "p": "x"})["key"]

    def call(self, method: str, body, kind: str = "sync"):
        header = {"v": 11, "k": self.key, "c": "anki,test,linux", "s": self.session}
        r = httpx.post(
            f"{self.url}{kind}/{method}",
            headers={"anki-sync": json.dumps(header)},
            content=zstandard.ZstdCompressor().compress(json.dumps(body).encode()),
            timeout=60,
        )
        if r.status_code != 200:
            return r.status_code
        assert r.headers["anki-original-size"]
        return json.loads(zstandard.ZstdDecompressor().stream_reader(r.content).read())


def test_web_requests_wait_for_a_sync_in_progress(hub):
    raw = RawDevice(hub)
    meta = raw.call("meta", {"v": 11, "cv": "test"})
    raw.call("start", {"minUsn": meta["usn"], "lnewer": False})

    done = threading.Event()

    def web_request():
        api(hub).get("/api/decks")
        done.set()

    threading.Thread(target=web_request, daemon=True).start()
    time.sleep(0.5)
    assert not done.is_set(), "a web request ran in the middle of a sync"
    raw.call("abort", {})
    assert done.wait(10)


def test_an_abandoned_sync_is_rolled_back(hub, monkeypatch):
    monkeypatch.setattr(store_module, "HOLD_IDLE_LIMIT", 0.3)
    raw = RawDevice(hub)
    meta = raw.call("meta", {"v": 11, "cv": "test"})
    raw.call("start", {"minUsn": meta["usn"], "lnewer": False})
    with hub.store.held(hub.store.holder()) as col:
        nid = col.find_notes("")[0]
    raw.call("applyGraves", {"chunk": {"cards": [], "notes": [nid], "decks": []}})
    time.sleep(0.5)
    # The next web request finds the session idle, rolls it back and proceeds.
    assert api(hub).get(f"/api/notes/{nid}").status_code == 200
    assert raw.call("applyChanges", {"changes": {"models": [], "decks": [[], []], "tags": []}}) == 409


def test_a_device_store_does_not_serve_syncs(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from kioku.app import create_app
    from kioku.store import Store, set_store

    set_store(Store(tmp_path / "collection.anki2", seed_demo=False, device=True))
    try:
        with TestClient(create_app()) as client:
            assert client.post("/sync/meta").status_code == 404
            assert client.get("/api/sync/devices").json() == {"enabled": False, "devices": []}
    finally:
        set_store(None)


def test_a_new_collection_closes_the_old_sync_servers_media_database(tmp_path):
    from fastapi import FastAPI

    from kioku.store import Store, set_store
    from kioku.sync import routes

    from .conftest import open_files

    app = FastAPI()
    first = Store(tmp_path / "a" / "collection.anki2", seed_demo=False)
    second = Store(tmp_path / "b" / "collection.anki2", seed_demo=False)
    try:
        set_store(first)
        routes._server(app).media()
        old_media = str(hub_db_path(first.path).resolve())
        assert old_media in open_files()
        set_store(second)
        routes._server(app).media()
        assert old_media not in open_files()
        routes.stop(app)
    finally:
        set_store(None)
        first.close()
        second.close()
