"""How Anki's sync protocol (version 11) travels over HTTP.

Every request is a POST to ``sync/<method>`` or ``msync/<method>``. An
``anki-sync`` header carries JSON with the protocol version (``v``), the
device's host key (``k``), the client's version string (``c``) and a
session key (``s``) that ties the requests of one sync together. The body
is zstd-compressed: JSON for most methods, raw bytes for a full upload or a
zip of media files. Replies are compressed the same way and say how large
they are uncompressed in ``anki-original-size``, which clients require.

Errors are plain HTTP statuses, and clients treat a few of them specially:
403 means the host key is not (or no longer) valid, 409 a conflicting sync,
400 that something went wrong mid-sync and a full sync is needed, 501 that
the client is too old. The body is shown to the user, so it should be
readable.
"""

from __future__ import annotations

import io
import json
import os
from dataclasses import dataclass
from typing import Any

import zstandard

SYNC_VERSION_MIN = 8
SYNC_VERSION_MAX = 11
# Version 11 introduced the header and zstd. Older clients sent multipart
# forms; nothing still in use needs them.
SYNC_VERSION_ZSTD = 11

# Anki's server accepts 100 MB per request by default, 300 MB once
# decompressed; a collection larger than that can only be uploaded.
MAX_PAYLOAD = int(os.environ.get("MAX_SYNC_PAYLOAD_MEGS", "100")) * 1024 * 1024
MAX_PAYLOAD_UNCOMPRESSED = MAX_PAYLOAD * 3

HEADER = "anki-sync"
ORIGINAL_SIZE = "anki-original-size"


class SyncHttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def bad_request(message: str) -> SyncHttpError:
    return SyncHttpError(400, message)


def forbidden(message: str = "This device is not signed in. Sign in again to sync.") -> SyncHttpError:
    return SyncHttpError(403, message)


def conflict(message: str) -> SyncHttpError:
    return SyncHttpError(409, message)


@dataclass
class SyncRequest:
    version: int
    host_key: str
    client_version: str
    session_key: str
    body: bytes
    ip: str = ""

    def json(self) -> Any:
        if not self.body:
            return {}
        try:
            return json.loads(self.body)
        except ValueError as exc:
            raise bad_request(f"Malformed request: {exc}") from exc


def parse_header(raw: str | None) -> dict:
    if not raw:
        raise SyncHttpError(501, "This client is too old to sync with Kioku. Please update it.")
    try:
        header = json.loads(raw)
        if not isinstance(header, dict):
            raise ValueError("not an object")
    except ValueError as exc:
        raise bad_request(f"Bad sync header: {exc}") from exc
    return header


def decode_request(header_value: str | None, body: bytes, ip: str = "") -> SyncRequest:
    header = parse_header(header_value)
    try:
        version = int(header.get("v", 0))
    except (TypeError, ValueError):
        version = 0
    if version < SYNC_VERSION_ZSTD or version > SYNC_VERSION_MAX:
        raise SyncHttpError(501, "This client's sync protocol is not supported. Please update it.")
    return SyncRequest(
        version=version,
        host_key=str(header.get("k") or ""),
        client_version=str(header.get("c") or ""),
        session_key=str(header.get("s") or ""),
        body=decompress(body),
        ip=ip,
    )


def decompress(body: bytes) -> bytes:
    if not body:
        return b""
    reader = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(body))
    out = bytearray()
    try:
        while True:
            chunk = reader.read(1 << 20)
            if not chunk:
                break
            out += chunk
            if len(out) > MAX_PAYLOAD_UNCOMPRESSED:
                raise SyncHttpError(413, "The request is too large.")
    except zstandard.ZstdError as exc:
        raise bad_request(f"Could not decode the request: {exc}") from exc
    return bytes(out)


def compress(data: bytes) -> bytes:
    return zstandard.ZstdCompressor(level=3).compress(data)


def encode_json(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode()
