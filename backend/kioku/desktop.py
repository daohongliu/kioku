"""The backend of the Kioku desktop app.

The Electron app starts it as ``python -m kioku desktop --data-dir DIR``.
It serves the same app as the server, from a collection of its own in DIR,
on 127.0.0.1 and a port the system picks, and keeps that collection in
step with a Kioku server (see ``kioku.sync.client``).

Only the app may use it. Electron makes a random token for each launch and
passes it in ``KIOKU_DESKTOP_TOKEN``; every request must carry the token in
an ``X-Kioku-Token`` header, which Electron adds to its windows' requests.
Other programs on the computer, and web pages open in a browser, get
nothing from the port. Requests must also name the loopback address in
their Host header, which keeps out DNS rebinding. (Without a token, as when
a developer runs this by hand, anything on this computer may connect.)

Once it is listening it prints one line of JSON to standard output,
``{"ready": true, "port": 51234, "version": "…"}``. With ``--watch-stdin``
it shuts down when its standard input closes, so it never outlives the app.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import socket
import sys
import threading
from pathlib import Path

import uvicorn

from . import __version__

TOKEN_HEADER = b"x-kioku-token"


class DesktopGate:
    """ASGI middleware that answers only the desktop app's own windows."""

    def __init__(self, app, token: str, port: int):
        self.app = app
        self.token = token.encode()
        self.hosts = {f"127.0.0.1:{port}".encode(), f"localhost:{port}".encode()}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            allowed = headers.get(b"host") in self.hosts and hmac.compare_digest(
                headers.get(TOKEN_HEADER, b""), self.token
            )
            if not allowed:
                await send(
                    {"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"text/plain")]}
                )
                await send({"type": "http.response.body", "body": b"This is the Kioku app's own backend."})
                return
        elif scope["type"] != "lifespan":
            return
        await self.app(scope, receive, send)


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="python -m kioku desktop", description="Run the Kioku desktop app's backend.")
    parser.add_argument("--data-dir", required=True, help="folder for the collection, its media and backups")
    parser.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: one the system picks)")
    parser.add_argument("--watch-stdin", action="store_true", help="shut down when standard input closes")
    parser.add_argument("--log-level", default="warning")
    args = parser.parse_args(argv)

    data = Path(args.data_dir).expanduser().resolve()
    data.mkdir(parents=True, exist_ok=True)
    configure(data)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", args.port))
    port = sock.getsockname()[1]

    from .app import app

    token = os.environ.pop("KIOKU_DESKTOP_TOKEN", "")
    served = DesktopGate(app, token, port) if token else app
    server = uvicorn.Server(
        uvicorn.Config(served, log_level=args.log_level, timeout_graceful_shutdown=5, access_log=False)
    )
    if args.watch_stdin:
        _exit_when_stdin_closes(server)
    asyncio.run(_serve(server, sock, port))


def configure(data: Path) -> None:
    """Settings for a desktop collection in ``data``, before anything opens it."""
    os.environ["KIOKU_COLLECTION"] = str(data / "collection.anki2")
    os.environ["KIOKU_DEVICE"] = "1"
    # A new collection starts empty, so that signing in to a server simply
    # downloads the collection there.
    os.environ["KIOKU_NO_DEMO"] = "1"
    # The token stands in for the web app's sign-in.
    for name in ("KIOKU_PASSWORD_HASH", "KIOKU_MCP_PASSWORD_HASH", "KIOKU_AUTH_DB"):
        os.environ.pop(name, None)
    # Anki's sync client reports this to the server, whose list of devices
    # then shows "Kioku 0.1.0 on macOS".
    os.environ.setdefault("PLATFORM", f"kioku-{_os_name()}:{__version__}")


def _os_name() -> str:
    if sys.platform == "darwin":
        return "mac"
    if sys.platform.startswith("win"):
        return "win"
    return "linux"


async def _serve(server: uvicorn.Server, sock: socket.socket, port: int) -> None:
    async def announce() -> None:
        while not server.started:
            if server.should_exit:
                return
            await asyncio.sleep(0.02)
        print(json.dumps({"ready": True, "port": port, "version": __version__}), flush=True)

    task = asyncio.create_task(announce())
    try:
        await server.serve(sockets=[sock])
    finally:
        task.cancel()


def _exit_when_stdin_closes(server: uvicorn.Server) -> None:
    def wait() -> None:
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except (OSError, ValueError):
            pass
        server.should_exit = True

    threading.Thread(target=wait, name="kioku-stdin", daemon=True).start()
