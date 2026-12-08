"""HTTP routes for syncing: Anki's protocol under /sync and /msync, and the device list.

The protocol routes sit at the site root because that is where Anki
clients look: a device configured with ``https://kioku.example.com/`` as
its sync server posts to ``https://kioku.example.com/sync/meta`` and so
on. They authenticate with host keys rather than the web app's cookie.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from anki.media import media_paths_from_col_path

from ..auth import password_hash_from_env
from ..store import CollectionBusy, Store, get_store, hub_db_path
from .devices import Devices
from .hub import CollectionSync
from .media import MediaServer
from .wire import (
    HEADER,
    MAX_PAYLOAD,
    ORIGINAL_SIZE,
    SyncHttpError,
    SyncRequest,
    bad_request,
    compress,
    decode_request,
    encode_json,
    forbidden,
)

log = logging.getLogger("kioku.sync")

SESSION_METHODS = {"applyGraves", "applyChanges", "chunk", "applyChunk", "sanityCheck2", "finish"}


def sync_enabled() -> bool:
    return os.environ.get("KIOKU_SYNC", "1").lower() not in ("0", "false", "off", "no")


class SyncServer:
    """Everything a hub needs to serve devices, created on first use."""

    def __init__(self, store: Store):
        self.store = store
        self.devices = Devices(Path(os.environ.get("KIOKU_AUTH_DB") or store.path.parent / "auth.db"))
        self._media: MediaServer | None = None
        self._media_lock = threading.Lock()
        self.collection = CollectionSync(store, self.media_usn)

    def media(self) -> MediaServer:
        with self._media_lock:
            if self._media is None:
                self.store.become_hub()
                folder = media_paths_from_col_path(str(self.store.path))[0]
                self._media = MediaServer(hub_db_path(self.store.path), Path(folder))
            return self._media

    def media_usn(self) -> int:
        media = self.media()
        # Devices skip the media sync when this number has not moved, so
        # files the web app added since the last sync must be counted now.
        media.scan_folder()
        return media.last_usn()

    def close(self) -> None:
        if self._media is not None:
            self._media.close()

    # --------------------------------------------------------------- dispatch

    def handle(self, kind: str, method: str, req: SyncRequest) -> bytes:
        if kind == "sync" and method == "hostKey":
            return encode_json(self.host_key(req))
        device = self.devices.find(req.host_key)
        if device is None:
            raise forbidden()
        if method in ("meta", "begin"):
            # Once per sync: note when the device was last seen, and what it runs.
            client = req.json().get("cv" if method == "meta" else "v") or req.client_version
            self.devices.touch(device, str(client))
        device_id = device["id"]
        if kind == "msync":
            return self.handle_media(method, req)
        sync = self.collection
        if method == "meta":
            return encode_json(sync.meta(req, device_id))
        if method == "start":
            return encode_json(sync.start(req, device_id))
        if method in SESSION_METHODS:
            return encode_json(sync.step(method, req, device_id))
        if method == "abort":
            return encode_json(sync.abort(req, device_id))
        if method == "upload":
            return sync.upload(req, device_id)
        if method == "download":
            return sync.download(req, device_id)
        raise SyncHttpError(404, f"Unknown sync method: {method}")

    def host_key(self, req: SyncRequest) -> dict:
        body = req.json()
        if self.devices.blocked():
            raise SyncHttpError(429, "Too many wrong passwords. Try again in 15 minutes.")
        key = self.devices.sign_in(
            str(body.get("u") or ""), str(body.get("p") or ""), password_hash_from_env(), req.client_version
        )
        if key is None:
            raise forbidden("That password is not right.")
        log.info("a device signed in to sync")
        self.store.become_hub()
        return {"key": key}

    def handle_media(self, method: str, req: SyncRequest) -> bytes:
        media = self.media()
        if method == "begin":
            body = req.json()
            if not body.get("v"):
                raise bad_request("Missing client version.")
            media.scan_folder()
            return encode_json({"data": {"usn": media.last_usn(), "sk": req.host_key}, "err": ""})
        if method == "mediaChanges":
            body = req.json()
            return encode_json({"data": media.changes_since(int(body.get("lastUsn") or 0)), "err": ""})
        if method == "uploadChanges":
            return encode_json({"data": media.upload(req.body), "err": ""})
        if method == "downloadFiles":
            files = req.json().get("files") or []
            if not isinstance(files, list):
                raise bad_request("Malformed request.")
            return media.download([str(f) for f in files])
        if method == "mediaSanity":
            return encode_json({"data": media.sanity_check(int(req.json().get("local") or 0)), "err": ""})
        raise SyncHttpError(404, f"Unknown media sync method: {method}")


def _server(app: FastAPI) -> SyncServer:
    store = get_store()
    server = getattr(app.state, "sync_server", None)
    if server is None or server.store is not store:
        server = SyncServer(store)
        app.state.sync_server = server
    return server


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_PAYLOAD:
        raise SyncHttpError(413, "The request is too large.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_PAYLOAD:
            raise SyncHttpError(413, "The request is too large.")
    return bytes(body)


def install(app: FastAPI) -> None:
    router = APIRouter()

    async def endpoint(kind: str, method: str, request: Request) -> Response:
        try:
            if not sync_enabled() or get_store().device:
                raise SyncHttpError(404, "This Kioku does not accept syncs.")
            raw = await _read_body(request)
            ip = request.client.host if request.client else ""
            req = decode_request(request.headers.get(HEADER), raw, ip)
            server = _server(app)
            data = await run_in_threadpool(server.handle, kind, method, req)
        except SyncHttpError as exc:
            if exc.status >= 500:
                log.error("sync %s/%s: %s", kind, method, exc.message)
            return Response(exc.message, status_code=exc.status, media_type="text/plain")
        except CollectionBusy as exc:
            return Response(str(exc), status_code=409, media_type="text/plain")
        except Exception:
            log.exception("sync %s/%s failed", kind, method)
            return Response("The server hit an unexpected error.", status_code=500, media_type="text/plain")
        return Response(
            compress(data), media_type="application/octet-stream", headers={ORIGINAL_SIZE: str(len(data))}
        )

    @router.post("/sync/{method}", include_in_schema=False)
    async def sync_method(method: str, request: Request) -> Response:
        return await endpoint("sync", method, request)

    @router.post("/msync/{method}", include_in_schema=False)
    async def media_method(method: str, request: Request) -> Response:
        return await endpoint("msync", method, request)

    # -------------------------------------------------- the web app's view

    @router.get("/api/sync/devices")
    def list_devices() -> dict[str, Any]:
        store = get_store()
        if store.device or not sync_enabled():
            return {"enabled": False, "devices": []}
        return {"enabled": True, "hub": store.hub, "devices": _server(app).devices.all()}

    @router.delete("/api/sync/devices/{device_id}")
    def remove_device(device_id: str) -> dict[str, bool]:
        if get_store().device or not sync_enabled():
            raise HTTPException(404, "Sync is not enabled.")
        if not _server(app).devices.remove(device_id):
            raise HTTPException(404, "No such device.")
        return {"ok": True}

    app.include_router(router)

