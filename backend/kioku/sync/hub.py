"""The server half of Anki's collection sync, run against Kioku's own collection.

This is a port of the sync server inside Anki (``rslib/src/sync``), so any
Anki client can sync with Kioku: the Kioku desktop app, which uses Anki's
own client code, and also Anki desktop, AnkiDroid and AnkiMobile pointed at
Kioku as a self-hosted server. Anki's server cannot be used directly, as it
needs exclusive use of the collection file and Kioku's web app has it open.

A normal sync exchanges only what changed since the device last synced.
Every row carries an update sequence number (usn): the server's counter at
the time of the change. The device says which number it last saw, and both
sides send each other everything newer:

    meta          compare modification times; decide whether to sync at all
    start         open a transaction, return the server's deletions
    applyGraves   the device's deletions
    applyChanges  swap note types, decks, deck options, tags (and settings)
    chunk         the server's changed cards, notes and reviews, in batches
    applyChunk    the device's, in batches
    sanityCheck2  compare object counts; a mismatch means a full sync
    finish        commit, bump the counter

When both sides changed the same card or note, the newer modification time
wins. When the schema changed (a note type gained a field, say), the two
copies can no longer be merged, and the device uploads or downloads the
whole collection instead (``upload`` / ``download``).

All of one sync runs in one database transaction, so a sync that fails
halfway leaves nothing behind. While it runs the collection is held, and
web requests wait (see ``Store.hold``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable

from anki.collection import Collection, StripHtmlMode
from anki.utils import ids2str

from ..store import Store, promote_pending_changes
from .wire import (
    MAX_PAYLOAD_UNCOMPRESSED,
    SYNC_VERSION_MAX,
    SYNC_VERSION_MIN,
    SyncHttpError,
    SyncRequest,
    bad_request,
    conflict,
)

log = logging.getLogger("kioku.sync")

CHUNK_SIZE = 250
# A device gives up on a request after 30 seconds without progress, so a
# sync waits less than that for another device's sync to finish.
WAIT_FOR_OTHER_DEVICE = 20.0
CORRUPT_MESSAGE = "Your upload was corrupt. Please use Check Database, or restore from backup."
INTERRUPTED = "This sync was interrupted. Please sync again."


class Session:
    """One device's sync, from ``start`` to ``finish``. Holds the collection meanwhile."""

    def __init__(self, session_key: str, device_id: str):
        self.key = session_key
        self.device_id = device_id
        self.server_usn = 0
        self.client_usn = 0
        self.client_is_newer = False
        # ids still to send, filled on the first ``chunk`` request
        self.unsent: dict[str, list[int]] | None = None
        self.in_transaction = False
        self.touched = time.monotonic()
        # Whether the device sent anything; if not, open pages need not reload.
        self.received = False

    def idle_for(self) -> float:
        return time.monotonic() - self.touched

    def abandon(self, col: Collection) -> None:
        if self.in_transaction:
            self.in_transaction = False
            col._backend.db_rollback()


def same_device(device_id: str) -> Callable[[object], bool]:
    """For ``Store.hold``: a device that starts again has given up on its old session."""
    return lambda holder: isinstance(holder, Session) and holder.device_id == device_id


class CollectionSync:
    """The ``/sync/*`` methods, other than signing in."""

    def __init__(self, store: Store, media_usn: Callable[[], int]):
        self.store = store
        self.media_usn = media_usn

    # ----------------------------------------------------------- stateless

    def meta(self, req: SyncRequest, device_id: str) -> dict:
        body = req.json()
        version = body.get("v", 0)
        if not isinstance(version, int) or not SYNC_VERSION_MIN <= version <= SYNC_VERSION_MAX:
            raise SyncHttpError(501, "This client's sync protocol is not supported. Please update it.")
        self.store.become_hub()
        with self.store.col(evict=same_device(device_id), wait=WAIT_FOR_OTHER_DEVICE) as col:
            mod, scm, usn = col.db.first("select mod, scm, usn from col")
            empty = not col.db.scalar("select exists(select 1 from cards)")
        if self.store.path.stat().st_size > MAX_PAYLOAD_UNCOMPRESSED:
            # Too large for a normal sync's chunks: only full syncs are possible.
            scm = int(time.time() * 1000)
        return {
            "mod": mod,
            "scm": scm,
            "usn": usn,
            "ts": int(time.time()),
            "msg": "",
            "cont": True,
            "hostNum": 0,
            "empty": empty,
            "media_usn": self.media_usn(),
        }

    def upload(self, req: SyncRequest, device_id: str) -> bytes:
        """Replace the whole collection with the device's (a one-way sync)."""
        data = req.body
        if len(data) >= MAX_PAYLOAD_UNCOMPRESSED:
            return b"collection exceeds size limit"
        self.store.become_hub()
        folder = self.store.path.parent
        with tempfile.TemporaryDirectory(dir=folder, prefix=".upload-") as tmp:
            candidate = Path(tmp) / "collection.anki2"
            candidate.write_bytes(data)
            if not _usable_collection(candidate):
                return CORRUPT_MESSAGE.encode()
            with self.store.closed(evict=same_device(device_id), wait=WAIT_FOR_OTHER_DEVICE) as path:
                for suffix in ("-wal", "-shm"):
                    Path(str(path) + suffix).unlink(missing_ok=True)
                os.replace(candidate, path)
        log.info("collection replaced by a full upload")
        return b"OK"

    def download(self, req: SyncRequest, device_id: str) -> bytes:
        """The whole collection, for a device that is replacing its own."""
        req.json()

        def prepare(col: Collection) -> None:
            promote_pending_changes(col)
            col.db.execute("update col set usn = usn + 1")

        with self.store.closed(
            evict=same_device(device_id), before=prepare, changed=False, wait=WAIT_FOR_OTHER_DEVICE
        ) as path:
            return path.read_bytes()

    def abort(self, req: SyncRequest, device_id: str) -> None:
        holder = self.store.holder()
        if isinstance(holder, Session) and holder.device_id == device_id:
            self.store.abandon(holder)
        return None

    # ------------------------------------------------------------ the session

    def start(self, req: SyncRequest, device_id: str) -> dict:
        if not req.session_key:
            raise bad_request("Missing session key.")
        body = req.json()
        self.store.become_hub()
        session = Session(req.session_key, device_id)
        self.store.hold(session, evict=same_device(device_id), wait=WAIT_FOR_OTHER_DEVICE)
        try:
            with self.store.held(session) as col:
                assert col is not None
                session.server_usn = col.db.scalar("select usn from col")
                session.client_usn = int(body.get("minUsn", 0))
                session.client_is_newer = bool(body.get("lnewer", False))
                col._backend.db_begin()
                session.in_transaction = True
                promote_pending_changes(col)
                # Unbury cards if a new day started since they were buried.
                col._backend.sched_timing_today()
                graves = pending_graves(col, session.client_usn)
                legacy = body.get("graves")
                if legacy:
                    # Older clients (AnkiDroid) send their deletions here.
                    graves_in = _int_graves(legacy)
                    apply_graves(col, graves_in, session.server_usn)
                    session.received |= any(graves_in.values())
        except Exception as exc:
            self.store.abandon(session)
            if isinstance(exc, SyncHttpError):
                raise
            log.exception("sync start failed")
            raise bad_request(f"The server could not start the sync: {exc}") from exc
        session.touched = time.monotonic()
        return graves

    def step(self, method: str, req: SyncRequest, device_id: str) -> Any:
        session = self.store.holder()
        if not isinstance(session, Session) or session.key != req.session_key or session.device_id != device_id:
            raise conflict(INTERRUPTED)
        body = req.json()
        handler = {
            "applyGraves": self._apply_graves,
            "applyChanges": self._apply_changes,
            "chunk": self._chunk,
            "applyChunk": self._apply_chunk,
            "sanityCheck2": self._sanity_check,
            "finish": self._finish,
        }[method]
        with self.store.held(session) as col:
            if col is None:
                raise conflict(INTERRUPTED)
            try:
                result = handler(col, session, body)
            except Exception as exc:
                # Usually the device sent something that does not fit (a note
                # without its note type, say). As in Anki's server, roll back
                # and answer 400, which makes the device ask for a full sync.
                self.store.abandon(session)
                if isinstance(exc, SyncHttpError):
                    raise
                log.exception("sync step %s failed", method)
                raise bad_request(f"The server could not apply this sync ({method}): {exc}") from exc
            session.touched = time.monotonic()
            return result

    def _apply_graves(self, col: Collection, session: Session, body: dict) -> None:
        graves = _int_graves(body.get("chunk") or {})
        apply_graves(col, graves, session.server_usn)
        session.received |= any(graves.values())

    def _apply_changes(self, col: Collection, session: Session, body: dict) -> dict:
        ours = local_changes(col, session.client_usn, send_config=not session.client_is_newer)
        changes = body.get("changes") or {}
        apply_changes(col, changes, session.server_usn)
        session.received |= any(_nonempty(v) for v in changes.values())
        return ours

    def _chunk(self, col: Collection, session: Session, body: dict) -> dict:
        if session.unsent is None:
            session.unsent = {
                table: col.db.list(f"select id from {table} where usn >= ?", session.client_usn)
                for table in ("revlog", "cards", "notes")
            }
        return take_chunk(col, session.unsent)

    def _apply_chunk(self, col: Collection, session: Session, body: dict) -> None:
        chunk = body.get("chunk") or {}
        apply_chunk(col, chunk, session.client_usn)
        session.received |= any(chunk.get(table) for table in ("revlog", "cards", "notes"))

    def _sanity_check(self, col: Collection, session: Session, body: dict) -> dict:
        client = body.get("client")
        server = sanity_counts(col)
        if server is None or not isinstance(client, list) or len(client) != 8:
            ok = False
        else:
            # Due counts and deletions are not compared (as in Anki's server).
            client = [[0, 0, 0], *client[1:4], 0, *client[5:]]
            server[4] = 0
            ok = client == server
        if not ok:
            log.info("sanity check failed: device %s, server %s", client, server)
            # Roll back now instead of waiting for the device to abort.
            self.store.abandon(session)
        return {"status": "ok" if ok else "bad", "c": client, "s": server}

    def _finish(self, col: Collection, session: Session, body: dict) -> int:
        now = int(time.time() * 1000)
        col.db.execute("update col set ls = ?", now)
        col.db.execute("update col set usn = usn + 1")
        col._backend.db_commit()
        session.in_transaction = False
        # After the commit, so that both sides end up with the same time.
        col.db.execute("update col set mod = ?", now)
        self.store.release(session, changed=session.received)
        return now


def _nonempty(value: Any) -> bool:
    """Whether part of a device's changes holds anything ("decks" is a pair of lists)."""
    if isinstance(value, list):
        return any(_nonempty(v) if isinstance(v, list) else True for v in value)
    return bool(value)


# ------------------------------------------------------------------ deletions


GRAVE_KINDS = {"cards": 0, "notes": 1, "decks": 2}


def pending_graves(col: Collection, since_usn: int) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {"cards": [], "decks": [], "notes": []}
    names = {v: k for k, v in GRAVE_KINDS.items()}
    for oid, kind in col.db.all("select oid, type from graves where usn >= ?", since_usn):
        if kind in names:
            out[names[kind]].append(oid)
    return out


def _int_graves(graves: Any) -> dict[str, list[int]]:
    if not isinstance(graves, dict):
        raise bad_request("Malformed deletions.")
    return {kind: [int(x) for x in graves.get(kind) or []] for kind in GRAVE_KINDS}


def apply_graves(col: Collection, graves: dict[str, list[int]], usn: int) -> None:
    # Same order as Anki: notes, then cards, then decks.
    for kind, table in (("notes", "notes"), ("cards", "cards"), ("decks", "decks")):
        ids = graves.get(kind) or []
        if not ids:
            continue
        col.db.executemany(f"delete from {table} where id = ?", [[i] for i in ids])
        col.db.executemany(
            "insert or ignore into graves (usn, oid, type) values (?, ?, ?)",
            [[usn, i, GRAVE_KINDS[kind]] for i in ids],
        )


# --------------------------------------------- note types, decks, tags, config


def local_changes(col: Collection, since_usn: int, send_config: bool) -> dict:
    """What changed here since ``since_usn``, in the legacy JSON the protocol uses."""
    backend = col._backend

    def changed(table: str) -> list[int]:
        return col.db.list(f"select id from {table} where usn >= ?", since_usn)

    changes: dict[str, Any] = {
        "models": [json.loads(backend.get_notetype_legacy(i)) for i in changed("notetypes")],
        "decks": [
            [json.loads(backend.get_deck_legacy(i)) for i in changed("decks")],
            [json.loads(backend.get_deck_config_legacy(i)) for i in changed("deck_config")],
        ],
        "tags": col.db.list("select tag from tags where usn >= ?", since_usn),
    }
    if send_config:
        # The side whose collection changed more recently sends all its settings.
        changes["conf"] = json.loads(backend.get_all_config())
        col.db.execute("update config set usn = 0 where usn != 0")
        changes["crt"] = col.db.scalar("select crt from col")
    return changes


def apply_changes(col: Collection, changes: dict, usn: int) -> None:
    for notetype in changes.get("models") or []:
        merge_notetype(col, notetype)
    decks_and_options = changes.get("decks") or []
    for deck in (decks_and_options[0] if len(decks_and_options) > 0 else None) or []:
        merge_deck(col, deck)
    for config in (decks_and_options[1] if len(decks_and_options) > 1 else None) or []:
        merge_deck_config(col, config)
    for tag in changes.get("tags") or []:
        register_tag(col, tag, usn)
    if changes.get("crt") is not None:
        col.db.execute("update col set crt = ?", int(changes["crt"]))
    if changes.get("conf") is not None:
        col.db.execute("delete from config")
        for key, value in changes["conf"].items():
            col._backend.set_config_json(key=key, value_json=json.dumps(value).encode(), undoable=False)


def merge_notetype(col: Collection, notetype: dict) -> None:
    ntid = int(notetype["id"])
    existing = col.db.scalar("select mtime_secs from notetypes where id = ?", ntid)
    if existing is not None:
        if existing > notetype.get("mod", 0):
            return  # ours is newer
        fields = col.db.scalar("select count() from fields where ntid = ?", ntid)
        templates = col.db.scalar("select count() from templates where ntid = ?", ntid)
        if fields != len(notetype.get("flds") or []) or templates != len(notetype.get("tmpls") or []):
            raise bad_request("A note type's fields or card types changed on both sides. A full sync is needed.")
        # Anki's server overwrites the stored note type as it is. The backend
        # only does that when adding one, so remove the old copy first.
        col.db.execute("delete from notetypes where id = ?", ntid)
    col._backend.add_or_update_notetype(
        json=json.dumps(notetype).encode(), preserve_usn_and_mtime=True, skip_checks=True
    )


def merge_deck(col: Collection, deck: dict) -> None:
    existing = col.db.scalar("select mtime_secs from decks where id = ?", int(deck["id"]))
    if existing is not None and existing > deck.get("mod", 0):
        return
    col._backend.add_or_update_deck_legacy(deck=json.dumps(deck).encode(), preserve_usn_and_mtime=True)


def merge_deck_config(col: Collection, config: dict) -> None:
    dcid = int(config["id"])
    existing = col.db.scalar("select mtime_secs from deck_config where id = ?", dcid)
    if existing is not None and existing > config.get("mod", 0):
        return
    col._backend.add_or_update_deck_config_legacy(json.dumps(config).encode())
    # The backend stamps it as modified now; keep the device's time and usn.
    col.db.execute(
        "update deck_config set mtime_secs = ?, usn = ? where id = ?",
        int(config.get("mod", 0)),
        int(config.get("usn", 0)),
        dcid,
    )


def _normalize_tag_component(component: str) -> str:
    out = unicodedata.normalize("NFC", component)
    out = "".join(c for c in out if not (ord(c) < 128 and (ord(c) < 32 or ord(c) == 127)) and c not in " 　")
    out = out.strip()
    return out or "blank"


def register_tag(col: Collection, tag: str, usn: int) -> None:
    """Add a tag the device knows, unless it exists already in some letter case."""
    name = "::".join(_normalize_tag_component(c) for c in tag.split("::"))
    if col.db.scalar("select tag from tags where tag = ?", name) is not None:
        return
    # Match the letter case of an existing parent ("Lang::fr" under "lang").
    parts = name.split("::")
    for depth in range(len(parts) - 1, 0, -1):
        parent = col.db.scalar("select tag from tags where tag = ?", "::".join(parts[:depth]))
        if parent is not None:
            name = "::".join([parent, *parts[depth:]])
            break
    col.db.execute("insert or replace into tags (tag, usn, collapsed) values (?, ?, 1)", name, usn)


# ------------------------------------------------------ cards, notes, reviews


CARD_COLUMNS = "id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, lapses, left, odue, odid, flags, data"
REVLOG_COLUMNS = "id, cid, usn, ease, ivl, lastIvl, factor, time, type"
REVIEW_KINDS = {0, 1, 2, 3, 4, 5}


def take_chunk(col: Collection, unsent: dict[str, list[int]]) -> dict:
    """Up to 250 of the remaining changed objects, taking from each kind in turn."""
    taken: dict[str, list[int]] = {"revlog": [], "notes": [], "cards": []}
    limit = CHUNK_SIZE
    while limit > 0:
        before = limit
        for table in ("revlog", "notes", "cards"):
            if unsent[table]:
                taken[table].append(unsent[table].pop())
                limit -= 1
        if limit == before:
            break
    chunk: dict[str, Any] = {"done": limit > 0}
    if taken["revlog"]:
        chunk["revlog"] = [
            [*row[:8], row[8] if row[8] in REVIEW_KINDS else 0]
            for row in col.db.all(f"select {REVLOG_COLUMNS} from revlog where id in {ids2str(taken['revlog'])}")
        ]
    if taken["cards"]:
        chunk["cards"] = col.db.all(f"select {CARD_COLUMNS} from cards where id in {ids2str(taken['cards'])}")
    if taken["notes"]:
        chunk["notes"] = [
            [nid, guid, mid, mod, usn, _join_tags(_split_tags(tags)), flds, "", "", 0, ""]
            for nid, guid, mid, mod, usn, tags, flds in col.db.all(
                f"select id, guid, mid, mod, usn, tags, flds from notes where id in {ids2str(taken['notes'])}"
            )
        ]
    return chunk


def apply_chunk(col: Collection, chunk: dict, pending_usn: int) -> None:
    """Store the device's objects, keeping ours where we changed them more recently."""
    revlog = chunk.get("revlog") or []
    if revlog:
        col.db.executemany(
            f"insert or ignore into revlog ({REVLOG_COLUMNS}) values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [_revlog_row(entry) for entry in revlog],
        )
    cards = chunk.get("cards") or []
    if cards:
        keep = _ours_if_newer(col, "cards", [(int(c[0]), int(c[4])) for c in cards], pending_usn)
        rows = [_card_row(c) for c in cards if int(c[0]) not in keep]
        if rows:
            col.db.executemany(f"insert or replace into cards ({CARD_COLUMNS}) values ({', '.join('?' * 18)})", rows)
    notes = chunk.get("notes") or []
    if notes:
        keep = _ours_if_newer(col, "notes", [(int(n[0]), int(n[3])) for n in notes], pending_usn)
        notetypes: dict[int, tuple[int, int]] = {}
        rows = [_note_row(col, n, notetypes) for n in notes if int(n[0]) not in keep]
        if rows:
            col.db.executemany(
                "insert or replace into notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data)"
                " values (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '')",
                rows,
            )


def _ours_if_newer(col: Collection, table: str, incoming: list[tuple[int, int]], pending_usn: int) -> set[int]:
    """Ids whose copy here changed since the device last synced and is not older than the device's."""
    ids = [i for i, _ in incoming]
    ours = {i: (usn, mod) for i, usn, mod in col.db.all(f"select id, usn, mod from {table} where id in {ids2str(ids)}")}
    keep = set()
    for i, mod in incoming:
        if i in ours:
            usn, our_mod = ours[i]
            if usn >= pending_usn and our_mod >= mod:
                keep.add(i)
    return keep


def _revlog_row(entry: list) -> list:
    rid, cid, usn, ease, ivl, last_ivl, factor, taken, kind = (entry + [0] * 9)[:9]
    return [
        int(rid),
        int(cid),
        int(usn),
        int(ease),
        int(ivl),
        int(last_ivl),
        int(factor),
        int(taken),
        kind if kind in REVIEW_KINDS else 0,
    ]


def _card_row(entry: list) -> list:
    if len(entry) < 18:
        raise bad_request("Malformed card.")
    row = list(entry[:18])
    for i in (4, 8, 9, 14):  # mod, due, ivl, odue may arrive as floats
        row[i] = int(row[i])
    row[17] = row[17] or ""
    return row


INVALID_FIELD_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _note_row(col: Collection, entry: list, notetypes: dict[int, tuple[int, int]]) -> list:
    if len(entry) < 7:
        raise bad_request("Malformed note.")
    nid, guid, mid, mod, usn, tags, flds = entry[:7]
    mid = int(mid)
    if mid not in notetypes:
        try:
            nt = json.loads(col._backend.get_notetype_legacy(mid))
        except Exception as exc:
            raise bad_request(f"A note's note type is missing ({mid}).") from exc
        notetypes[mid] = (max(1, len(nt.get("flds") or [])), int(nt.get("sortf", 0)))
    field_count, sort_index = notetypes[mid]
    fields = [INVALID_FIELD_CHARS.sub("", f) for f in str(flds).split("\x1f")]
    if len(fields) != field_count:
        raise bad_request(f"A note has {len(fields)} fields, but its note type has {field_count}.")
    first = _strip_html(col, fields[0])
    sort_field = first if sort_index == 0 else _strip_html(col, fields[sort_index] if sort_index < len(fields) else "")
    checksum = int(hashlib.sha1(first.encode()).hexdigest()[:8], 16)
    return [
        int(nid),
        guid,
        mid,
        int(mod),
        int(usn),
        _join_tags(_split_tags(str(tags))),
        "\x1f".join(fields),
        sort_field,
        checksum,
    ]


def _strip_html(col: Collection, text: str) -> str:
    return col._backend.strip_html(text=text, mode=StripHtmlMode.PRESERVE_MEDIA_FILENAMES)


def _split_tags(tags: str) -> list[str]:
    return [t for t in re.split("[ 　]", tags) if t]


def _join_tags(tags: list[str]) -> str:
    return f" {' '.join(tags)} " if tags else ""


# --------------------------------------------------------------- sanity check


def sanity_counts(col: Collection) -> list | None:
    """Object counts in the order the protocol uses; None if any row is unsent (usn -1)."""
    for table in ("cards", "notes", "revlog", "graves", "decks", "deck_config", "tags", "notetypes"):
        if col.db.scalar(f"select exists(select 1 from {table} where usn = -1)"):
            return None

    def count(table: str) -> int:
        return col.db.scalar(f"select count() from {table}")

    return [
        [0, 0, 0],
        count("cards"),
        count("notes"),
        count("revlog"),
        count("graves"),
        count("notetypes"),
        count("decks"),
        count("deck_config"),
    ]


def _usable_collection(path: Path) -> bool:
    """Whether an uploaded file opens as a collection and passes SQLite's integrity check."""
    try:
        col = Collection(str(path))
    except Exception:
        log.warning("uploaded collection does not open", exc_info=True)
        return False
    try:
        return col.db.scalar("pragma integrity_check") == "ok"
    except Exception:
        log.warning("uploaded collection is damaged", exc_info=True)
        return False
    finally:
        col.close()
