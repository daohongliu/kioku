"""The device side of syncing: keeping this computer's collection in step with a server.

The Kioku desktop app runs the same backend as the server, on a collection
of its own (``Store(device=True)``), and syncs it with a Kioku server the
way Anki desktop syncs with AnkiWeb. Anki's Rust code does the exchange;
this module decides when to sync and remembers how it went, for the app to
show.

A sync runs when the app starts; half a minute after changes made here stop
(and at most five minutes after the first of them); every ten minutes, to
pick up changes made on other devices; when the app asks (the window comes
back into focus, the network returns, the user presses Sync, the app is
about to quit); and again after a failure, waiting longer each time.

Most syncs exchange only what changed. When the two collections cannot be
merged that way (a note type's fields or templates changed, the two copies
have never synced, or a sync failed its consistency check), one whole
collection has to replace the other, and the user chooses which. Only a new
and empty collection here is replaced without asking. A backup is made
before this computer's copy is replaced, and every half hour while the app
runs, in ``backups/`` next to the collection.

The server's address and this computer's host key are kept in
``sync.json`` next to the collection, readable only by its owner.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from anki.collection import Collection
from anki.errors import Interrupted, NetworkError, SyncError, SyncErrorKind
from anki.sync_pb2 import SyncAuth, SyncCollectionResponse, SyncLoginRequest

from ..store import Store

log = logging.getLogger("kioku.sync.client")

Required = SyncCollectionResponse.ChangesRequired
FULL_SYNCS = (Required.FULL_SYNC, Required.FULL_DOWNLOAD, Required.FULL_UPLOAD)

# When to sync, in seconds.
QUIET_AFTER_CHANGE = 30.0
MAX_DELAY_AFTER_CHANGE = 300.0
PERIODIC = 600.0
# The window coming back into focus syncs only if the last sync is older than this.
FOCUS_GAP = 120.0
RETRY_DELAYS = (30.0, 60.0, 120.0, 300.0, 600.0)
BACKUP_EVERY = 1800.0
MEDIA_POLL = 0.5

# Why the app may ask for a sync. "sign-in" and "manual" always sync; the
# others are automatic, and do nothing when automatic syncing is off.
# "focus" syncs only if the last sync is a while ago, and "quit" only if
# something here has not been sent yet.
ALWAYS = {"sign-in", "manual"}
AUTOMATIC = {"launch", "network", "resume"}


class SignInError(Exception):
    """Signing in failed; the message says why, for the person signing in."""


class Account:
    """The server this computer syncs with and its key there, kept in sync.json."""

    def __init__(self, path: Path):
        self.path = path
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = {}
        self.data: dict[str, Any] = data if isinstance(data, dict) else {}

    @property
    def server(self) -> str | None:
        return self.data.get("server")

    @property
    def key(self) -> str | None:
        return self.data.get("key")

    @property
    def auto(self) -> bool:
        return bool(self.data.get("auto", True))

    @property
    def last_sync(self) -> float | None:
        return self.data.get("lastSync")

    def auth(self) -> SyncAuth | None:
        if not (self.key and self.server):
            return None
        return SyncAuth(hkey=self.key, endpoint=self.server)

    def save(self, **changes: Any) -> None:
        self.data.update(changes)
        self.data = {k: v for k, v in self.data.items() if v is not None}
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)


def endpoint_for(address: str) -> str:
    """The sync endpoint for an address as typed: "kioku.example.com" becomes "https://kioku.example.com/".

    Without a scheme, https is assumed, except for this computer and the
    local network, where a server is more likely to run without TLS.
    """
    text = address.strip()
    if not text:
        raise SignInError("Enter your Kioku server's address.")
    if "://" not in text:
        host = urlsplit("//" + text).hostname or ""
        text = ("http://" if _is_local_host(host) else "https://") + text
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SignInError("That doesn't look like a web address.")
    path = parts.path if parts.path.endswith("/") else parts.path + "/"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _is_local_host(host: str) -> bool:
    if host == "localhost" or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def default_device_name() -> str:
    """What the server's device list calls this computer."""
    name = os.environ.get("KIOKU_DEVICE_NAME") or socket.gethostname()
    return name.removesuffix(".local").strip() or "Kioku desktop"


class SyncManager:
    """Decides when this computer syncs, runs the syncs on a thread of its own, and reports on them."""

    def __init__(self, store: Store, folder: Path | None = None, device_name: str | None = None):
        self.store = store
        folder = folder or store.path.parent
        self.account = Account(folder / "sync.json")
        self.backups = folder / "backups"
        self.device_name = device_name or default_device_name()
        with store.col() as col:
            self._messages = _rewordings(col)

        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._wake = False

        # What the app shows.
        self._state = "idle"  # idle, syncing, offline, error or conflict
        self._phase: str | None = None  # while syncing: changes, download or upload
        self._error: str | None = None
        self._signed_out_because: str | None = None
        self._conflict: dict[str, Any] | None = None
        self._pending = False  # changes here that the server has not seen
        self._schema_changed = False  # ...including one that only a full sync can carry
        self._media_active = False
        self._media_progress: dict[str, str] | None = None
        self._media_error: str | None = None

        # Scheduling.
        self._requests: set[str] = set()
        self._requested = 0  # requests made so far
        self._handled = 0  # requests dealt with (synced, or found unnecessary)
        self._check_changes = True
        self._first_change: float | None = None
        self._last_change: float | None = None
        self._last_attempt = 0.0
        self._failures = 0
        self._retry_at: float | None = None
        self._last_backup = 0.0

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="kioku-sync", daemon=True)
        self._thread.start()
        if self.account.auth() is not None and self.account.auto:
            self.request("launch")

    def stop(self, timeout: float = 15.0) -> None:
        """Stop syncing: abandon a sync in progress and make a last backup."""
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
        self.cancel()
        if self._thread is not None:
            self._thread.join(timeout)
        try:
            with self.store.col() as col:
                self._backup(col, force=False, wait=True)
        except Exception:
            log.exception("the backup on closing failed")

    # ---------------------------------------------------- what the app asks

    def status(self) -> dict[str, Any]:
        with self._cond:
            signed_in = self.account.auth() is not None
            state, phase = self._state, self._phase
            # A sync that was asked for is about to start: say so now, so that
            # the button responds at once rather than at the next check.
            queued = self._requests & (ALWAYS | {"download", "upload"})
            if signed_in and queued and state != "syncing":
                state = "syncing"
                phase = "download" if "download" in queued else "upload" if "upload" in queued else None
            out: dict[str, Any] = {
                "mode": "device",
                "rev": self.store.rev,
                "signedIn": signed_in,
                "server": self.account.server,
                "device": self.device_name,
                "auto": self.account.auto,
                "state": state if signed_in else "signedOut",
                "phase": phase,
                "error": self._error if signed_in else self._signed_out_because,
                "conflict": self._conflict,
                "pending": "full" if self._schema_changed else "changes" if self._pending else None,
                "lastSync": self.account.last_sync,
                "retryAt": self._retry_at,
                "media": {"active": self._media_active, "progress": self._media_progress, "error": self._media_error},
                "backups": str(self.backups),
            }
            syncing = self._state == "syncing"
        if syncing:
            out["progress"] = self._progress()
        return out

    def request(self, reason: str, wait: float = 0.0) -> dict[str, Any]:
        """Ask for a sync; with ``wait``, return once it has run (or after that many seconds)."""
        with self._cond:
            if self.account.auth() is None:
                return self.status()
            self._requests.add(reason)
            self._requested += 1
            ticket = self._requested
            self._wake = True
            self._cond.notify_all()
            deadline = time.monotonic() + wait
            while self._handled < ticket or (reason == "quit" and self._media_active):
                left = deadline - time.monotonic()
                if left <= 0 or self._stopping:
                    break
                self._cond.wait(left)
        return self.status()

    def local_change(self) -> None:
        """Something may have changed here (the app made a request that writes)."""
        with self._cond:
            self._last_change = time.time()
            self._check_changes = True
            self._wake = True
            self._cond.notify_all()

    def sign_in(self, address: str, password: str) -> dict[str, Any]:
        endpoint = endpoint_for(address)
        if not password:
            raise SignInError("Enter your Kioku password.")
        request = SyncLoginRequest(username=self.device_name, password=password, endpoint=endpoint)
        try:
            auth = self.store.backend.sync_login(request)
        except SyncError as exc:
            if exc.kind == SyncErrorKind.AUTH:
                raise SignInError("That password is not right.") from None
            raise SignInError(self._explain(exc, endpoint)[1]) from None
        except NetworkError as exc:
            raise SignInError(self._explain(exc, endpoint)[1]) from None
        with self._cond:
            # Another server's last sync says nothing about this one.
            same = endpoint == self.account.server
            self.account.save(server=endpoint, key=auth.hkey, lastSync=self.account.last_sync if same else None)
            self._state, self._phase, self._error, self._conflict = "idle", None, None, None
            self._signed_out_because = None
            self._failures, self._retry_at = 0, None
        return self.request("sign-in")

    def sign_out(self) -> dict[str, Any]:
        """Forget this computer's key. The collection here stays as it is."""
        with self._cond:
            self.account.save(key=None)
            self._state, self._phase, self._error, self._conflict = "idle", None, None, None
            self._signed_out_because = None
            self._requests.clear()
            self._failures, self._retry_at = 0, None
        self.cancel()
        return self.status()

    def resolve(self, keep: str) -> dict[str, Any]:
        """Replace one whole collection with the other: keep "server" (download) or "local" (upload)."""
        if keep not in ("server", "local"):
            raise ValueError("keep must be 'server' or 'local'")
        return self.request("download" if keep == "server" else "upload")

    def set_auto(self, auto: bool) -> dict[str, Any]:
        with self._cond:
            self.account.save(auto=auto)
            self._wake = True
            self._cond.notify_all()
        return self.status()

    def cancel(self) -> None:
        """Stop a sync in progress (the collection is left as it was before it)."""
        backend = self.store.backend
        backend.abort_sync()
        backend.abort_media_sync()

    # ------------------------------------------------------------ the thread

    def _run(self) -> None:
        while True:
            with self._cond:
                if self._stopping:
                    return
                if not self._wake:
                    self._cond.wait(self._sleep_time(time.time()))
                self._wake = False
                if self._stopping:
                    return
            try:
                self._tick()
            except Exception:  # pragma: no cover - a bug; keep the thread alive
                log.exception("sync manager")
                time.sleep(1)

    def _tick(self) -> None:
        with self._cond:
            check, self._check_changes = self._check_changes, False
        if check:
            self._note_local_changes()
        if self._media_active:
            self._poll_media()
        reason, ticket = self._take_due(time.time())
        if reason is not None:
            self._sync(reason)
        if ticket:
            with self._cond:
                self._handled = max(self._handled, ticket)
                self._cond.notify_all()
        if time.time() - self._last_backup >= BACKUP_EVERY:
            self._last_backup = time.time()
            try:
                with self.store.col() as col:
                    self._backup(col, force=False, wait=False)
            except Exception:
                log.exception("backup failed")

    def _take_due(self, now: float) -> tuple[str | None, int]:
        """The sync to run now, if any, and the last request it answers."""
        with self._cond:
            requests, self._requests = self._requests, set()
            ticket = self._requested if requests else 0
            if self.account.auth() is None:
                return None, ticket
            for full in ("download", "upload"):
                if full in requests:
                    return full, ticket
            if requests & ALWAYS:
                return "changes", ticket
            if not self.account.auto or self._state == "conflict":
                return None, ticket
            if requests & AUTOMATIC:
                return "changes", ticket
            if "focus" in requests and (self._pending or now - (self.account.last_sync or 0) >= FOCUS_GAP):
                return "changes", ticket
            if "quit" in requests and self._pending:
                return "changes", ticket
            if self._retry_at is not None:
                return ("changes" if now >= self._retry_at else None), ticket
            if self._pending and self._last_change is not None and self._first_change is not None:
                if now - self._last_change >= QUIET_AFTER_CHANGE or now - self._first_change >= MAX_DELAY_AFTER_CHANGE:
                    return "changes", ticket
            if now - self._last_attempt >= PERIODIC:
                return "changes", ticket
            return None, ticket

    def _sleep_time(self, now: float) -> float:
        """How long the thread may sleep before something falls due. Call with the condition held."""
        if self._requests:
            return 0.0
        times = [self._last_backup + BACKUP_EVERY]
        if self._media_active:
            times.append(now + MEDIA_POLL)
        if self.account.auth() is not None and self.account.auto and self._state != "conflict":
            if self._retry_at is not None:
                times.append(self._retry_at)
            else:
                times.append(self._last_attempt + PERIODIC)
                if self._pending and self._last_change is not None and self._first_change is not None:
                    times.append(min(self._last_change + QUIET_AFTER_CHANGE, self._first_change + MAX_DELAY_AFTER_CHANGE))
        return max(0.05, min(times) - now)

    # -------------------------------------------------------------- syncing

    def _sync(self, how: str) -> None:
        auth = self.account.auth()
        if auth is None:
            return
        with self._cond:
            self._state, self._phase, self._error = "syncing", how, None
            self._last_attempt = time.time()
        try:
            if how == "changes":
                outcome = self._normal_sync(auth)
            else:
                conflict = self._conflict or {}
                self._full_sync(auth, upload=how == "upload", media_usn=conflict.get("mediaUsn"))
                outcome = "synced"
        except Interrupted:
            log.info("sync cancelled")
            self._finish("idle")
        except Exception as exc:
            state, message = self._explain(exc, auth.endpoint)
            if state not in ("offline", "signedOut"):
                log.warning("sync failed: %s", exc)
            self._failed(state, message, exc)
        else:
            if outcome == "conflict":
                self._finish("conflict")
            else:
                with self._cond:
                    self.account.save(lastSync=time.time())
                    self._conflict, self._failures, self._retry_at = None, 0, None
                self._finish("idle")
        self._note_local_changes()

    def _normal_sync(self, auth: SyncAuth) -> str:
        with self.store.col() as col:
            # Working out today's date may store a missing setting; let that
            # happen now rather than during the sync, where it would look
            # like something that came in.
            _ = col.sched.today
            before = _fingerprint(col)
            out = col.sync_collection(auth, sync_media=True)
            if out.new_endpoint:
                with self._cond:
                    self.account.save(server=out.new_endpoint)
                auth = SyncAuth(hkey=auth.hkey, endpoint=out.new_endpoint)
            if out.required in FULL_SYNCS:
                if out.required == Required.FULL_DOWNLOAD and _brand_new(col):
                    # This computer has nothing yet: take the server's collection.
                    with self._cond:
                        self._phase = "download"
                    self._replace(col, auth, upload=False, media_usn=out.server_media_usn)
                    return "synced"
                with self._cond:
                    self._conflict = {
                        "upload": out.required != Required.FULL_DOWNLOAD,
                        "download": out.required != Required.FULL_UPLOAD,
                        "localEmpty": out.required == Required.FULL_DOWNLOAD,
                        "serverEmpty": out.required == Required.FULL_UPLOAD,
                        "mediaUsn": out.server_media_usn,
                    }
                return "conflict"
            if _fingerprint(col) != before:
                self.store.rev += 1
        with self._cond:
            self._media_active = True
            self._media_error = None
        return "synced"

    def _full_sync(self, auth: SyncAuth, upload: bool, media_usn: int | None) -> None:
        with self.store.col() as col:
            self._replace(col, auth, upload=upload, media_usn=media_usn)

    def _replace(self, col: Collection, auth: SyncAuth, upload: bool, media_usn: int | None) -> None:
        """Replace the server's collection with this one, or this one with the server's."""
        if not upload:
            self._backup(col, force=True, wait=True)
        col.close_for_full_sync()
        try:
            col.full_upload_or_download(auth=auth, server_usn=media_usn, upload=upload)
        finally:
            # Anki reopens the collection itself, whatever happened.
            col.reopen(after_full_sync=True)
        if not upload:
            self.store.rev += 1
        if media_usn is None:
            col.sync_media(auth)
        with self._cond:
            self._media_active = True
            self._media_error = None
        log.info("full sync: %s", "uploaded" if upload else "downloaded")

    def _finish(self, state: str) -> None:
        with self._cond:
            self._state, self._phase = state, None
            self._cond.notify_all()

    def _failed(self, state: str, message: str, exc: Exception) -> None:
        if state == "signedOut":
            with self._cond:
                self.account.save(key=None)
                self._signed_out_because = message
                self._conflict, self._failures, self._retry_at = None, 0, None
            self._finish("idle")
            return
        if self._messages.get(str(exc)) == SANITY_CHECK_FAILED:
            # The two copies disagree; only a full sync can fix that, and
            # marking the schema changed makes the next sync ask for one.
            with self.store.col() as col:
                col.set_schema_modified()
        with self._cond:
            delay = RETRY_DELAYS[min(self._failures, len(RETRY_DELAYS) - 1)]
            self._failures += 1
            self._retry_at = time.time() + delay
            self._error = message
        self._finish(state)

    def _note_local_changes(self) -> None:
        with self.store.col() as col:
            mod, scm, last_sync = col.db.first("select mod, scm, ls from col")
        with self._cond:
            pending = mod > last_sync
            if pending and not self._pending:
                self._first_change = time.time()
                self._last_change = self._last_change or self._first_change
            self._pending = pending
            self._schema_changed = scm > last_sync

    def _poll_media(self) -> None:
        try:
            status = self.store.backend.media_sync_status()
        except Interrupted:
            active, error, progress = False, None, None
        except Exception as exc:
            active, error, progress = False, self._explain(exc, self.account.server)[1], None
            log.warning("media sync failed: %s", exc)
        else:
            active, error = status.active, None
            p = status.progress
            progress = {"checked": p.checked, "added": p.added, "removed": p.removed}
        with self._cond:
            self._media_active = active
            self._media_progress = progress if active else None
            if error:
                self._media_error = error
            self._cond.notify_all()

    def _progress(self) -> dict[str, Any] | None:
        try:
            progress = self.store.backend.latest_progress()
        except Exception:  # pragma: no cover
            return None
        kind = progress.WhichOneof("value")
        if kind == "full_sync":
            return {"transferred": progress.full_sync.transferred, "total": progress.full_sync.total}
        if kind == "normal_sync":
            return {"stage": progress.normal_sync.stage}
        return None

    def _backup(self, col: Collection, force: bool, wait: bool) -> None:
        self.backups.mkdir(parents=True, exist_ok=True)
        col.create_backup(backup_folder=str(self.backups), force=force, wait_for_completion=wait)

    # --------------------------------------------------------------- errors

    def _explain(self, exc: BaseException, endpoint: str | None) -> tuple[str, str]:
        """What a failure means for the app: a state, and a sentence to show."""
        host = (urlsplit(endpoint).netloc if endpoint else "") or "the server"
        if isinstance(exc, NetworkError):
            match = re.search(r"\((\d{3})\b", str(exc))
            if match is None:
                return "offline", f"Can't reach {host}."
            code = int(match.group(1))
            return "error", HTTP_ERRORS.get(code, "{host} answered with an error ({code}).").format(host=host, code=code)
        if isinstance(exc, SyncError):
            if exc.kind == SyncErrorKind.AUTH:
                return "signedOut", f"{host} no longer accepts this computer. Sign in again to keep syncing."
            message = self._messages.get(str(exc))
            return "error", (message or str(exc)).format(host=host)
        log.exception("unexpected sync error", exc_info=exc)
        return "error", str(exc) or type(exc).__name__


SANITY_CHECK_FAILED = (
    "This computer and {host} disagree about what the collection holds, so nothing was exchanged. "
    "The next sync will ask which copy to keep."
)

HTTP_ERRORS = {
    401: "Something in front of {host} asked for a password. It must let requests to /sync/ and /msync/ through to Kioku.",
    404: "{host} does not accept syncs. Check the address, and that the server runs Kioku with syncing on.",
    413: "The collection is too large for {host} to accept.",
    429: "Too many wrong passwords. Try again in 15 minutes.",
}


def _rewordings(col: Collection) -> dict[str, str]:
    """Anki's messages for sync failures, which speak of AnkiWeb, in Kioku's words."""
    tr = col.tr
    return {
        tr.sync_conflict(): "{host} is busy with another device's sync. Kioku will try again shortly.",
        tr.sync_server_error(): "{host} ran into a problem. Kioku will try again later.",
        tr.sync_client_too_old(): "{host} runs a newer version of Kioku. Update this app to keep syncing.",
        tr.sync_sanity_check_failed(): SANITY_CHECK_FAILED,
        tr.sync_clock_off(): "This computer's clock is wrong by more than five minutes. Correct it, then sync again.",
    }


def _fingerprint(col: Collection) -> list:
    """Changes when a sync brings something in, but not when it only sends.

    Sending marks rows as sent without touching their modification times, so
    sums of those times (and row counts) move only for rows that came in.
    """
    return [
        col.db.first(sql)
        for sql in (
            "select count(), total(mod) from notes",
            "select count(), total(mod) from cards",
            "select count(), max(id) from revlog",
            "select count(), total(mtime_secs) from decks",
            "select count(), total(mtime_secs) from deck_config",
            "select count(), total(mtime_secs) from notetypes",
            "select count(), total(mtime_secs) from config",
            "select count() from tags",
        )
    ]


def _brand_new(col: Collection) -> bool:
    """A collection that has never synced and holds no notes."""
    return col.db.scalar("select ls from col") == 0 and col.note_count() == 0
