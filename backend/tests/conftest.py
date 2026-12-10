import gc
import os
import sys

import pytest
from fastapi.testclient import TestClient

from kioku.app import create_app
from kioku.store import Store, set_store


def open_files() -> set[str]:
    """Regular files this process has open, by path (empty where it cannot tell)."""
    fd_dir = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"
    paths = set()
    for fd in os.listdir(fd_dir):
        try:
            path = os.readlink(os.path.join(fd_dir, fd))
        except OSError:
            continue
        if path.startswith("/") and not path.startswith("/dev/") and os.path.isfile(path):
            paths.add(path)
    return paths


@pytest.fixture(autouse=True)
def no_leaked_files(request):
    """Fail a test that leaves a database (or any other file) open.

    The cycle collector is off while the test runs. A SQLite connection
    refers to itself, so one that is dropped without being closed keeps its
    file open until the collector happens to run; with it off, the leak
    shows up here every time instead of only on a busy server.
    """
    if sys.platform != "linux":
        # Only /proc gives the paths behind descriptors reliably.
        yield
        return
    gc.collect()
    before = open_files()
    gc.disable()
    try:
        yield
        leaked = open_files() - before
    finally:
        gc.enable()
        gc.collect()
    assert not leaked, f"{request.node.name} left files open: {sorted(leaked)}"


@pytest.fixture()
def client(tmp_path):
    store = Store(tmp_path / "collection.anki2", seed_demo=True)
    set_store(store)
    with TestClient(create_app()) as c:
        yield c
    set_store(None)


@pytest.fixture()
def deck_ids(client):
    def walk(nodes):
        for n in nodes:
            yield n["fullName"], n["id"]
            yield from walk(n["children"])

    return dict(walk(client.get("/api/decks").json()["decks"]))
