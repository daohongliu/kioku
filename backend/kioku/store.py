"""Owns the single open Anki collection.

The Rust backend behind ``anki.collection.Collection`` is not safe to use
from several threads at once, and FastAPI runs plain ``def`` endpoints in a
thread pool. Every access therefore goes through one re-entrant lock.

Two things build on that lock.

A sync from another device spans several HTTP requests and keeps one
database transaction open from the first to the last. While it runs, the
collection is *held* by the sync session: ordinary requests wait for it to
finish, so nothing they write can land in the middle of the exchange. A
session that goes quiet (the device lost its connection, say) is rolled back
and the waiting requests carry on. The sync code lives in ``kioku.sync``.

A collection that devices sync with is a *hub*. Anki marks a change made on
a device with the update sequence number -1, meaning "not sent to the server
yet"; a server instead marks it with the collection's current number, which
is how the next device to sync learns about it. Kioku's web app edits the
hub directly, so the hub's collection is opened the way Anki's own sync
server opens it. A collection becomes a hub the first time a device syncs
with it (``become_hub``); until then it behaves exactly as before, which
keeps a collection that Anki desktop also uses safe from surprises.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Protocol

from anki._backend import RustBackend
from anki.collection import Collection
from anki.errors import InvalidInput

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "collection.anki2"

# A sync session that has made no request for this long is abandoned.
HOLD_IDLE_LIMIT = 30.0
# How long an ordinary request waits for a sync to finish before giving up.
HOLD_WAIT_LIMIT = 60.0

# Every table whose rows carry an update sequence number.
USN_TABLES = ("cards", "notes", "revlog", "graves", "decks", "deck_config", "tags", "notetypes", "config")

log = logging.getLogger("kioku.store")


class CollectionBusy(RuntimeError):
    """A sync kept the collection for longer than a request is willing to wait."""


class Holder(Protocol):
    """Something that keeps the collection across several requests (a sync session)."""

    def idle_for(self) -> float: ...

    def abandon(self, col: Collection) -> None:
        """Undo whatever is half done. Called with the store's lock held."""


def hub_db_path(collection_path: Path) -> Path:
    """The hub's own sync bookkeeping (the media index) lives next to the collection.

    Its existence is also what marks a collection as a hub.
    """
    return collection_path.with_name(collection_path.stem + ".sync.db")


class Store:
    def __init__(
        self,
        path: str | os.PathLike | None = None,
        seed_demo: bool | None = None,
        *,
        device: bool = False,
    ):
        env_path = os.environ.get("KIOKU_COLLECTION") or os.environ.get("BETTER_ANKI_COLLECTION")
        self.path = Path(path or env_path or DEFAULT_PATH).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # A device keeps a local copy and syncs it with a hub; it never serves one.
        self.device = device
        self.hub = not device and hub_db_path(self.path).exists()
        # Bumped whenever the collection changes underneath the web app (a
        # sync, a full upload), so open pages know to reload their data.
        self.rev = 0
        self._lock = threading.RLock()
        self._released = threading.Condition(self._lock)
        self._holder: Holder | None = None
        is_new = not self.path.exists()
        self._col = self._open()
        try:
            self._prepare(is_new, seed_demo)
        except BaseException:
            # Nobody gets a store to close, so close its collection here.
            self._col.close()
            raise

    def _prepare(self, is_new: bool, seed_demo: bool | None) -> None:
        if is_new:
            # Fresh collections get the modern scheduler (FSRS). Existing
            # collections keep whatever the user chose in Anki.
            self._col.set_config("fsrs", True)
            if seed_demo is None:
                seed_demo = not (os.environ.get("KIOKU_NO_DEMO") or os.environ.get("BETTER_ANKI_NO_DEMO"))
            if seed_demo:
                from .seed import seed_collection

                seed_collection(self._col)
        elif _has_unused_tags(self._col):
            # Tidy tags left behind before unused tags were removed automatically.
            self._col.tags.clear_unused_tags()

    def _open(self, backend: RustBackend | None = None) -> Collection:
        if backend is None:
            backend = RustBackend(server=self.hub)
        return Collection(str(self.path), backend=backend)

    def _reopen(self) -> None:
        """Close and reopen the collection, dropping every cache and the undo history."""
        backend = self._col._backend
        try:
            self._col.close()
        except Exception:  # pragma: no cover - closing a broken collection
            log.exception("closing the collection failed")
        self._col = self._open(backend)

    @property
    def backend(self) -> RustBackend:
        """The Rust backend, for calls that leave the collection alone.

        Signing in to a sync server, reading progress and stopping a sync can
        happen while another thread uses the collection, so they need no lock.
        The backend outlives reopening the collection.
        """
        return self._col._backend

    # ------------------------------------------------------------ ordinary use

    @contextmanager
    def col(self, evict=None, wait: float = HOLD_WAIT_LIMIT) -> Iterator[Collection]:
        with self._lock:
            self._wait_for_holder(evict, wait)
            yield self._col

    def close(self) -> None:
        with self._lock:
            if self._holder is not None:
                self._evict(self._holder)
            self._col.close()

    # --------------------------------------------------------- sync sessions

    def _wait_for_holder(self, evict=None, wait: float = HOLD_WAIT_LIMIT) -> None:
        """Block until no sync session holds the collection. Call with the lock held."""
        deadline = time.monotonic() + wait
        while self._holder is not None:
            holder = self._holder
            if holder.idle_for() > HOLD_IDLE_LIMIT or (evict is not None and evict(holder)):
                self._evict(holder)
                continue
            left = deadline - time.monotonic()
            if left <= 0:
                raise CollectionBusy("Another device is syncing. Try again in a moment.")
            self._released.wait(min(left, 1.0))

    def _evict(self, holder: Holder) -> None:
        log.info("abandoning an unfinished sync")
        try:
            holder.abandon(self._col)
        finally:
            self._holder = None
            self._reopen()
            self._released.notify_all()

    def hold(self, holder: Holder, evict=None, wait: float = HOLD_WAIT_LIMIT) -> None:
        """Give the collection to ``holder`` until ``release``.

        ``evict(current)`` may say that a session already holding the
        collection is stale and can be thrown away at once (the same device
        starting over); otherwise this waits for it like any request.
        """
        with self._lock:
            self._wait_for_holder(evict, wait)
            self._holder = holder

    @contextmanager
    def held(self, holder: Holder) -> Iterator[Collection | None]:
        """The collection, for one step of ``holder``'s session; None if it lost it."""
        with self._lock:
            yield self._col if self._holder is holder else None

    def holder(self) -> Holder | None:
        return self._holder

    def release(self, holder: Holder, *, changed: bool) -> None:
        """End ``holder``'s session. Its transaction must be committed or rolled back."""
        with self._lock:
            if self._holder is not holder:
                return
            self._holder = None
            self._reopen()
            if changed:
                self.rev += 1
            self._released.notify_all()

    def abandon(self, holder: Holder) -> None:
        """Roll back ``holder``'s session (if it still has one) and release the collection."""
        with self._lock:
            if self._holder is holder:
                self._evict(holder)

    @contextmanager
    def closed(self, evict=None, before=None, changed: bool = True, wait: float = HOLD_WAIT_LIMIT) -> Iterator[Path]:
        """Close the collection for a while, to read or replace the file itself.

        ``before(col)`` runs first, while it is still open.
        """
        with self._lock:
            self._wait_for_holder(evict, wait)
            if before is not None:
                before(self._col)
            backend = self._col._backend
            self._col.close()
            try:
                yield self.path
            finally:
                self._col = self._open(backend)
                if changed:
                    self.rev += 1

    def become_hub(self) -> None:
        """Start serving devices: reopen the collection the way a sync server does.

        Changes made so far carry -1; they are restamped with the current
        update sequence number, so the first device to sync receives them.
        """
        with self._lock:
            if self.hub or self.device:
                return
            self._wait_for_holder()
            promote_pending_changes(self._col)
            self._col.close()
            self.hub = True
            hub_db_path(self.path).touch()
            self._col = self._open()
            self.rev += 1


def promote_pending_changes(col: Collection) -> None:
    """Restamp rows marked "not yet sent" (usn -1) with the current usn."""
    for table in USN_TABLES:
        col.db.execute(f"update {table} set usn = (select usn from col) where usn = -1")


def drop_unused_tags(col: Collection) -> None:
    """Delete tags that no note uses any more.

    Call this right after a change that may have removed the last use of a
    tag. The cleanup is folded into that change's undo step, so one undo
    brings back the notes and their tags together.
    """
    step = col.undo_status().last_step
    col.tags.clear_unused_tags()
    fold_into_step(col, step)


def fold_into_step(col: Collection, step: int) -> None:
    """Merge the undo entries added since ``step`` into the change before them.

    ``undo_status().last_step`` is a counter, not always an entry on the undo
    stack: Anki folds consecutive edits of the same note into one entry, and an
    undo moves the entry it reverts to the redo stack. In those cases the
    newest entry still on the stack has a lower number, so step back to it.
    If none is found nearby, the new entries simply stay separate undo steps.
    """
    if not step:
        return
    for target in range(step, max(0, step - 50), -1):
        try:
            col.merge_undo_entries(target)
            return
        except InvalidInput:
            continue


def _has_unused_tags(col: Collection) -> bool:
    used = {t.lower() for (s,) in col.db.all("select tags from notes where tags != ''") for t in s.split()}
    return any(
        t.lower() not in used and not any(u.startswith(t.lower() + "::") for u in used) for t in col.tags.all()
    )


_store: Store | None = None


def get_store() -> Store:
    global _store
    if _store is None:
        _store = Store(device=bool(os.environ.get("KIOKU_DEVICE")))
    return _store


def set_store(store: Store | None) -> None:
    global _store
    _store = store


@contextmanager
def collection() -> Iterator[Collection]:
    with get_store().col() as col:
        yield col
