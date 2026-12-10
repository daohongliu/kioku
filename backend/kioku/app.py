from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import auth
from .routes import ahead, browse, decks, files, notes, review, stats
from .store import CollectionBusy, get_store, set_store
from .sync import routes as sync_routes

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_store()
    sync_routes.start(app)
    yield
    sync_routes.stop(app)
    store = get_store()
    store.close()
    set_store(None)


def create_app() -> FastAPI:
    app = FastAPI(title="Kioku", lifespan=lifespan)
    for module in (decks, review, ahead, browse, notes, stats, files):
        app.include_router(module.router)

    # Anki's sync protocol, so that devices can keep their own copy.
    sync_routes.install(app)

    # Sign-in: the login page, session cookies, and a gate in front of
    # everything else. Off when no password hash is configured.
    auth.install(app)

    @app.exception_handler(CollectionBusy)
    async def busy(_request: Request, exc: CollectionBusy):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.exception_handler(Exception)
    async def unexpected(_request: Request, exc: Exception):  # pragma: no cover
        return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=500)

    if (STATIC / "assets").exists():
        app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "Unknown endpoint.")
        # Resolve the folder too: when it's reached through a symlink, the
        # resolved file's parents never include the unresolved folder, and
        # every file would be answered with index.html instead.
        root = STATIC.resolve()
        candidate = (root / path).resolve()
        if path and root in candidate.parents and candidate.is_file():
            return FileResponse(candidate)
        index = STATIC / "index.html"
        if not index.exists():
            return JSONResponse(
                {"detail": "Frontend not built. Run `npm run build` in frontend/, or use `npm run dev`."},
                status_code=503,
            )
        return FileResponse(index)

    return app


app = create_app()
