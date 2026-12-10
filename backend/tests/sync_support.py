"""Helpers for the sync tests: servers in the background, and devices that sync with them.

A device here is a plain Anki collection driven by Anki's own sync client
(the same code the Kioku desktop app uses), so the tests exercise the real
protocol over real HTTP.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import uvicorn
import zstandard
from anki.collection import Collection
from anki.sync_pb2 import SyncCollectionResponse

from kioku.store import USN_TABLES, Store, set_store

Required = SyncCollectionResponse.ChangesRequired


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ThreadServer:
    """An ASGI app served by uvicorn on a background thread."""

    def __init__(self, app, port: int | None = None):
        self.port = port or free_port()
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> "ThreadServer":
        self.thread.start()
        deadline = time.time() + 20
        while not self.server.started:
            if time.time() > deadline or not self.thread.is_alive():
                raise RuntimeError("server did not start")
            time.sleep(0.02)
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=20)


class KiokuHub:
    """Kioku's server with a collection of its own, as deployed."""

    def __init__(self, folder: Path, seed: Path | None = None, seed_demo: bool = False):
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / "collection.anki2"
        if seed is not None:
            shutil.copy(seed, self.path)
        self.store = Store(self.path, seed_demo=seed_demo)
        set_store(self.store)
        from kioku.app import create_app

        self.app = create_app()
        self.http = ThreadServer(self.app).start()
        self.url = self.http.url

    def stop(self) -> None:
        self.http.stop()
        set_store(None)

    def media_folder(self) -> Path:
        return self.path.with_name("collection.media")


class RustHub:
    """Anki's own sync server (python -m anki.syncserver), for comparison."""

    USER, PASSWORD = "user", "pass"

    def __init__(self, folder: Path, seed: Path | None = None):
        self.base = folder
        user_folder = folder / self.USER
        user_folder.mkdir(parents=True, exist_ok=True)
        self.path = user_folder / "collection.anki2"
        if seed is not None:
            shutil.copy(seed, self.path)
        self.port = free_port()
        env = dict(
            os.environ,
            SYNC_USER1=f"{self.USER}:{self.PASSWORD}",
            SYNC_BASE=str(folder),
            SYNC_HOST="127.0.0.1",
            SYNC_PORT=str(self.port),
            RUST_LOG="warn",
        )
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "anki.syncserver"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self.url = f"http://127.0.0.1:{self.port}/"
        deadline = time.time() + 30
        while True:
            try:
                if httpx.get(self.url + "health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.time() > deadline or self.proc.poll() is not None:
                raise RuntimeError("Anki's sync server did not start")
            time.sleep(0.1)

    def stop(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=20)

    def media_folder(self) -> Path:
        return self.path.with_name("media")


class Device:
    """A collection on some device, syncing the way Anki and the Kioku desktop app do."""

    def __init__(self, folder: Path, endpoint: str, name: str = "device"):
        folder.mkdir(parents=True, exist_ok=True)
        self.name = name
        self.path = folder / "collection.anki2"
        self.col = Collection(str(self.path))
        self.endpoint = endpoint
        self.auth = None

    def login(self, password: str = "secret") -> None:
        self.auth = self.col.sync_login(self.name, password, self.endpoint)

    def sync(self, prefer: str = "download") -> str:
        """One sync; on a conflict needing a full sync, ``prefer`` says which way."""
        out = self.col.sync_collection(self.auth, True)
        required = out.required
        what = Required.Name(required)
        if required in (Required.FULL_DOWNLOAD, Required.FULL_UPLOAD, Required.FULL_SYNC):
            upload = required == Required.FULL_UPLOAD or (required == Required.FULL_SYNC and prefer == "upload")
            self.col.close_for_full_sync()
            try:
                self.col.full_upload_or_download(auth=self.auth, server_usn=out.server_media_usn, upload=upload)
            finally:
                self.col.reopen(after_full_sync=True)
            what += ":upload" if upload else ":download"
        self.wait_for_media()
        return what

    def wait_for_media(self, timeout: float = 60) -> None:
        deadline = time.time() + timeout
        while self.col.media_sync_status().active:
            if time.time() > deadline:
                raise TimeoutError("media sync did not finish")
            time.sleep(0.05)

    def close(self) -> None:
        self.col.close()


def make_seed(path: Path, notes: int = 6) -> Path:
    """A small collection prepared the way a server stores one (no unsent rows)."""
    col = Collection(str(path))
    basic = col.models.by_name("Basic")
    for i in range(notes):
        note = col.new_note(basic)
        note["Front"] = f"question {i}"
        note["Back"] = f"answer {i}"
        note.tags = ["seed", f"group{i % 2}"]
        col.add_note(note, 1)
    for table in USN_TABLES:
        col.db.execute(f"update {table} set usn = 0 where usn = -1")
    col.close()
    return path


# ------------------------------------------------------------------ snapshots

CONTENT_TABLES = {
    "notes": "select id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data from notes",
    "cards": "select * from cards",
    "revlog": "select * from revlog",
    "decks": "select id, name, mtime_secs, usn, common, kind from decks",
    "deck_config": "select id, name, mtime_secs, usn, config from deck_config",
    "notetypes": "select id, name, mtime_secs, usn, config from notetypes",
    "fields": "select * from fields",
    "templates": "select * from templates",
}


def snapshot(source: Collection | Path, tables=CONTENT_TABLES) -> dict[str, list]:
    """Table contents, sorted, for comparing two collections."""
    if isinstance(source, Collection):
        return _snapshot(source.db.all, tables)
    with closing(sqlite3.connect(source)) as db:
        db.create_collation("unicase", lambda a, b: (a.lower() > b.lower()) - (a.lower() < b.lower()))
        return _snapshot(lambda sql: db.execute(sql).fetchall(), tables)


def _snapshot(rows, tables) -> dict[str, list]:
    out = {name: sorted(tuple(bytes(v) if isinstance(v, memoryview) else v for v in r) for r in rows(sql)) for name, sql in tables.items()}
    out["tags"] = sorted(t.lower() for (t,) in rows("select tag from tags"))
    return out


def snapshot_diff(a: dict, b: dict, limit: int = 6) -> str:
    """Rows found in only one of two snapshots, table by table."""
    out = []
    for table in a:
        only_a = [r for r in a[table] if r not in b[table]]
        only_b = [r for r in b[table] if r not in a[table]]
        if only_a or only_b:
            out.append(f"{table}:")
            out += [f"  - {str(r)[:300]}" for r in only_a[:limit]]
            out += [f"  + {str(r)[:300]}" for r in only_b[:limit]]
    return "\n".join(out)


def media_files(folder: Path) -> dict[str, bytes]:
    if not folder.exists():
        return {}
    return {
        p.name: p.read_bytes()
        for p in folder.iterdir()
        if p.is_file() and not p.name.startswith(".kioku-") and p.name.lower() not in ("thumbs.db", ".ds_store")
    }


# --------------------------------------------------------------- the tee proxy


def _unzstd(data: bytes) -> bytes:
    if not data:
        return b""
    return zstandard.ZstdDecompressor().stream_reader(io.BytesIO(data)).read()


def _zstd(data: bytes) -> bytes:
    return zstandard.ZstdCompressor().compress(data)


class TeeProxy:
    """Sends every request from the devices to Kioku and to Anki's server, and compares the answers.

    Devices only ever see Kioku's answers. Both servers start from the same
    collection and receive the same requests, so any difference in what
    they answer (beyond clocks and keys) is a difference in behaviour.
    """

    def __init__(self, kioku_url: str, rust_url: str, rust_user: tuple[str, str], scratch: Path):
        from starlette.applications import Starlette
        from starlette.requests import Request
        from starlette.responses import Response
        from starlette.routing import Route

        self.kioku = kioku_url.rstrip("/")
        self.rust = rust_url.rstrip("/")
        self.rust_user = rust_user
        self.scratch = scratch
        self.keys: dict[str, str] = {}
        self.differences: list[str] = []
        self.calls: list[str] = []
        self.client = httpx.Client(timeout=120)
        self.lock = threading.Lock()

        def forward(request_path: str, headers: dict, body: bytes):
            header = json.loads(headers["anki-sync"])
            kioku = self.client.post(
                self.kioku + request_path,
                content=body,
                headers={"anki-sync": json.dumps(header), "content-type": "application/octet-stream"},
            )
            other = dict(header, k=self.keys.get(header.get("k", ""), ""))
            other_body = body
            if request_path == "/sync/hostKey":
                other_body = _zstd(json.dumps({"u": self.rust_user[0], "p": self.rust_user[1]}).encode())
            rust = self.client.post(
                self.rust + request_path,
                content=other_body,
                headers={"anki-sync": json.dumps(other), "content-type": "application/octet-stream"},
            )
            return kioku, rust

        async def handle(request: Request) -> Response:
            body = await request.body()
            path = request.url.path
            headers = dict(request.headers)
            from starlette.concurrency import run_in_threadpool

            def work():
                with self.lock:
                    kioku, rust = forward(path, headers, body)
                    self.calls.append(path)
                    self._compare(path, kioku, rust)
                    if path == "/sync/hostKey" and kioku.status_code == 200 and rust.status_code == 200:
                        k = json.loads(_unzstd(kioku.content))["key"]
                        self.keys[k] = json.loads(_unzstd(rust.content))["key"]
                    return kioku

            kioku = await run_in_threadpool(work)
            out_headers = {}
            if "anki-original-size" in kioku.headers:
                out_headers["anki-original-size"] = kioku.headers["anki-original-size"]
            return Response(kioku.content, status_code=kioku.status_code, headers=out_headers)

        app = Starlette(routes=[Route("/{path:path}", handle, methods=["POST"])])
        self.http = ThreadServer(app).start()
        self.url = self.http.url

    def stop(self) -> None:
        self.http.stop()
        self.client.close()

    def _differ(self, path: str, what: str, a: Any, b: Any) -> None:
        self.differences.append(f"{path}: {what}\n  kioku: {str(a)[:1500]}\n  anki:  {str(b)[:1500]}")

    def _compare(self, path: str, kioku: httpx.Response, rust: httpx.Response) -> None:
        if kioku.status_code != rust.status_code:
            self._differ(path, "status", (kioku.status_code, kioku.text[:300]), (rust.status_code, rust.text[:300]))
            return
        if kioku.status_code != 200:
            return
        a, b = _unzstd(kioku.content), _unzstd(rust.content)
        method = path.rsplit("/", 1)[-1]
        if method == "download":
            self._compare_collections(path, a, b)
            return
        if method == "downloadFiles":
            if _unzip_media(a) != _unzip_media(b):
                self._differ(path, "zip contents", sorted(_unzip_media(a)), sorted(_unzip_media(b)))
            return
        if method == "upload":
            if a != b:
                self._differ(path, "upload reply", a, b)
            return
        ja, jb = json.loads(a), json.loads(b)
        if method in ("hostKey", "finish"):
            return  # keys and clocks
        if method == "meta":
            for key in ("ts", "mod"):
                ja.pop(key, None)
                jb.pop(key, None)
        if method == "begin":
            ja["data"].pop("sk", None)
            jb["data"].pop("sk", None)
        if _normal(ja) != _normal(jb):
            self._differ(path, "reply", _normal(ja), _normal(jb))

    def _compare_collections(self, path: str, a: bytes, b: bytes) -> None:
        fa, fb = self.scratch / "tee-a.anki2", self.scratch / "tee-b.anki2"
        fa.write_bytes(a)
        fb.write_bytes(b)
        sa, sb = snapshot(fa), snapshot(fb)
        for table in sa:
            if sa[table] != sb[table]:
                self._differ(path, f"downloaded {table}", sa[table], sb[table])


def _normal(value: Any) -> Any:
    """Sort lists of objects by id so that order does not matter."""
    if isinstance(value, dict):
        return {k: _normal(v) for k, v in value.items()}
    if isinstance(value, list):
        items = [_normal(v) for v in value]
        try:
            return sorted(items, key=lambda v: json.dumps(v, sort_keys=True))
        except TypeError:
            return items
    return value


def _unzip_media(data: bytes) -> dict[str, bytes]:
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = json.loads(zf.read("_meta"))
    return {names[k]: zf.read(k) for k in names}
