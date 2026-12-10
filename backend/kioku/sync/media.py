"""The server half of Anki's media sync, for the files in ``collection.media``.

Media syncs separately from the collection and has its own counter. The
server keeps an index of every file it has seen, with a SHA-1 and the usn
of its last change (a deletion is an entry of size 0). A device asks for
the entries changed since the number it last saw, downloads what it lacks,
then uploads its own additions and deletions in zips of up to 25 files.
Finally both sides compare how many files they have.

Kioku's web app writes images straight into the media folder, so each sync
begins by looking for files that appeared, changed or vanished there since
the last scan, and records them as changes. Only files whose size or
modification time moved are hashed again.

The index is a port of ``rslib/src/sync/media/database/server`` and lives
in ``collection.sync.db`` next to the collection.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import sqlite3
import threading
import time
import unicodedata
import zipfile
from pathlib import Path

from .wire import bad_request, conflict

log = logging.getLogger("kioku.sync")

MAX_FILES_IN_ZIP = 25
MAX_FILE_SIZE = 100 * 1024 * 1024
MAX_FILENAME_BYTES = 255
TARGET_ZIP_BYTES = int(2.5 * 1024 * 1024)
CHANGES_PER_REQUEST = 1000
IGNORED_FILES = {"thumbs.db", ".ds_store"}
TEMP_PREFIX = ".kioku-incoming-"

SCHEMA = """
create table if not exists media (
  fname text not null primary key,
  csum blob not null,
  -- zero if the file has been deleted
  size int not null,
  usn int not null,
  mtime int not null
);
create index if not exists ix_usn on media (usn);
create table if not exists meta (
  last_usn int not null,
  total_bytes int not null,
  total_nonempty_files int not null
);
-- what each file on disk looked like when it was last indexed
create table if not exists disk (
  fname text not null primary key,
  size int not null,
  mtime_ns int not null
);
"""


def syncable_name(name: str) -> bool:
    try:
        encoded = name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return (
        0 < len(encoded) <= MAX_FILENAME_BYTES
        and unicodedata.is_normalized("NFC", name)
        and "/" not in name
        and "\\" not in name
        and name.lower() not in IGNORED_FILES
        and not name.startswith(TEMP_PREFIX)
    )


class MediaServer:
    def __init__(self, db_path: Path, folder: Path):
        self.db_path = db_path
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        # One connection, used by one thread at a time.
        self.lock = threading.RLock()
        self.db = sqlite3.connect(db_path, timeout=30, isolation_level=None, check_same_thread=False)
        try:
            with self.lock:
                self.db.executescript(SCHEMA)
                if self.db.execute("select count() from meta").fetchone()[0] == 0:
                    self.db.execute("insert into meta values (0, 0, 0)")
        except BaseException:
            self.db.close()
            raise

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def last_usn(self) -> int:
        with self.lock:
            return self.db.execute("select last_usn from meta").fetchone()[0]

    # ------------------------------------------------------------- bookkeeping

    def _transaction(self, op):
        """Run ``op(db, meta)`` in one exclusive transaction; meta is [last_usn, bytes, files]."""
        with self.lock:
            db = self.db
            db.execute("begin exclusive")
            try:
                meta = list(db.execute("select last_usn, total_bytes, total_nonempty_files from meta").fetchone())
                result = op(db, meta)
                db.execute("update meta set last_usn = ?, total_bytes = ?, total_nonempty_files = ?", meta)
                db.execute("commit")
                return result
            except BaseException:
                db.execute("rollback")
                raise

    @staticmethod
    def _entry(db: sqlite3.Connection, fname: str):
        return db.execute("select fname, csum, size, usn, mtime from media where fname = ?", (fname,)).fetchone()

    @staticmethod
    def _set(db: sqlite3.Connection, meta: list, fname: str, sha1: bytes, size: int, old_size: int | None) -> None:
        """Record an addition (old_size None), a replacement, or a deletion (size 0)."""
        meta[0] += 1
        if old_size:
            meta[1] -= old_size
            meta[2] -= 1
        if size:
            meta[1] += size
            meta[2] += 1
        db.execute(
            "insert or replace into media values (?, ?, ?, ?, ?)",
            (fname, sha1, size, meta[0], int(time.time())),
        )

    # ----------------------------------------------------- the media folder

    def scan_folder(self) -> int:
        """Record files added, changed or removed in the folder since the last scan."""
        on_disk: dict[str, tuple[int, int]] = {}
        try:
            with os.scandir(self.folder) as entries:
                for entry in entries:
                    if not entry.is_file(follow_symlinks=False) or not syncable_name(entry.name):
                        continue
                    st = entry.stat(follow_symlinks=False)
                    if 0 < st.st_size <= MAX_FILE_SIZE:
                        on_disk[entry.name] = (st.st_size, st.st_mtime_ns)
        except FileNotFoundError:
            return 0

        def op(db: sqlite3.Connection, meta: list) -> int:
            seen = {r[0]: (r[1], r[2]) for r in db.execute("select fname, size, mtime_ns from disk")}
            present = {r[0]: (r[1], r[2]) for r in db.execute("select fname, csum, size from media where size > 0")}
            changes = 0
            for name, stat in on_disk.items():
                if seen.get(name) == stat and name in present:
                    continue
                try:
                    data = (self.folder / name).read_bytes()
                except OSError:
                    continue
                sha1 = hashlib.sha1(data).digest()
                known = present.get(name)
                if known is None or known[0] != sha1:
                    self._set(db, meta, name, sha1, len(data), known[1] if known else None)
                    changes += 1
                db.execute("insert or replace into disk values (?, ?, ?)", (name, *stat))
            missing = [name for name in present if name not in on_disk]
            if missing and not on_disk:
                # An empty folder next to a full index looks like a missing
                # mount rather than a decision to delete everything.
                log.warning("media folder is empty; not treating %d files as deleted", len(missing))
                missing = []
            for name in missing:
                sha1, size = present[name]
                self._set(db, meta, name, sha1, 0, size)
                db.execute("delete from disk where fname = ?", (name,))
                changes += 1
            return changes

        changes = self._transaction(op)
        if changes:
            log.info("media folder: %d change(s) recorded", changes)
        return changes

    # ------------------------------------------------------ protocol methods

    def changes_since(self, usn: int) -> list[list]:
        with self.lock:
            rows = self.db.execute(
                "select fname, usn, case when size > 0 then lower(hex(csum)) else '' end"
                " from media where usn > ? order by usn limit ?",
                (usn, CHANGES_PER_REQUEST),
            ).fetchall()
        return [list(r) for r in rows]

    def upload(self, zip_data: bytes) -> list[int]:
        """Apply a device's additions and deletions; returns [processed, last_usn]."""
        changes = _unzip_upload(zip_data)

        def op(db: sqlite3.Connection, meta: list) -> int:
            for fname, data in changes:
                existing = self._entry(db, fname)
                existing = existing if existing and existing[2] > 0 else None
                path = self.folder / fname
                if data is None:
                    if existing is None:
                        continue  # already deleted
                    self._set(db, meta, fname, existing[1], 0, existing[2])
                    path.unlink(missing_ok=True)
                    db.execute("delete from disk where fname = ?", (fname,))
                    continue
                sha1 = hashlib.sha1(data).digest()
                if existing is not None and existing[1] == sha1:
                    continue  # identical
                self._set(db, meta, fname, sha1, len(data), existing[2] if existing else None)
                _write_file(path, data)
                st = path.stat()
                db.execute("insert or replace into disk values (?, ?, ?)", (fname, st.st_size, st.st_mtime_ns))
            return len(changes)

        processed = self._transaction(op)
        return [processed, self.last_usn()]

    def download(self, files: list[str]) -> bytes:
        """A zip of the requested files, stopping once it passes 2.5 MB."""
        if len(files) > MAX_FILES_IN_ZIP:
            raise bad_request("Too many files requested.")
        wanted: list[str] = []
        total = 0
        with self.lock:
            for fname in files:
                entry = self._entry(self.db, fname)
                if entry is None or entry[2] == 0:
                    raise conflict(f"missing/empty file entry: {fname}")
                wanted.append(fname)
                total += entry[2]
                if total > TARGET_ZIP_BYTES:
                    break
            out = io.BytesIO()
            names: dict[str, str] = {}
            with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as zf:
                for fname in wanted:
                    try:
                        data = (self.folder / fname).read_bytes()
                    except FileNotFoundError:
                        self._forget(fname)
                        raise conflict(f"requested a file that doesn't exist: {fname}") from None
                    index = str(len(names))
                    names[index] = fname
                    zf.writestr(index, data)
                zf.writestr("_meta", json.dumps(names))
        return out.getvalue()

    def _forget(self, fname: str) -> None:
        """Drop the entry of a file that has gone missing, without recording a deletion."""

        def op(db: sqlite3.Connection, meta: list) -> None:
            entry = self._entry(db, fname)
            if entry and entry[2] > 0:
                meta[1] = max(0, meta[1] - entry[2])
                meta[2] = max(0, meta[2] - 1)
                db.execute("delete from media where fname = ?", (fname,))
                db.execute("delete from disk where fname = ?", (fname,))

        self._transaction(op)

    def sanity_check(self, device_count: int) -> str:
        with self.lock:
            ours = self.db.execute("select total_nonempty_files from meta").fetchone()[0]
        return "OK" if ours == device_count else "mediaSanity"


def _unzip_upload(zip_data: bytes) -> list[tuple[str, bytes | None]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_data))
        with zf.open("_meta") as f:
            entries = json.loads(f.read(50 * 1024))
    except (zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise bad_request(f"Could not read the uploaded media: {exc}") from exc
    if not isinstance(entries, list) or len(entries) > MAX_FILES_IN_ZIP:
        raise bad_request("Too many files in one upload.")
    out: list[tuple[str, bytes | None]] = []
    for entry in entries:
        if not isinstance(entry, list) or not entry or not isinstance(entry[0], str):
            raise bad_request("Malformed media upload.")
        fname = entry[0]
        in_zip = entry[1] if len(entry) > 1 else None
        if len(fname.encode()) > MAX_FILENAME_BYTES:
            raise bad_request(f"Filename too long: {fname}")
        if not unicodedata.is_normalized("NFC", fname):
            raise bad_request(f"Filename was not in NFC: {fname}")
        if "/" in fname or "\\" in fname or fname in ("", ".", ".."):
            raise bad_request(f"Filename contained a separator: {fname}")
        if not in_zip:
            # null, or an empty string from older clients: a deletion
            out.append((fname, None))
            continue
        try:
            info = zf.getinfo(in_zip)
        except KeyError as exc:
            raise bad_request(f"Missing file in upload: {in_zip}") from exc
        if info.file_size > MAX_FILE_SIZE:
            raise bad_request("File too large.")
        with zf.open(info) as f:
            data = f.read(MAX_FILE_SIZE + 1)
        if not data:
            raise bad_request("File entry was zero bytes.")
        out.append((fname, data))
    return out


def _write_file(path: Path, data: bytes) -> None:
    tmp = path.with_name(f"{TEMP_PREFIX}{os.getpid()}-{threading.get_ident()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)
