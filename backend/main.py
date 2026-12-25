"""FastAPI server entrypoint for HKSRT - Local Subtitle Studio for Hong Kong Content Creators."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .config import FRONTEND_DIR
from .model_registry import download_hf_model  # noqa: F401 (re-exported for monkeypatching/compat)
from .routers import hardsubs_router, projects_router, subtitles_router, system_router
from .routers.deps import content_disposition as _content_disposition  # noqa: F401
from .routers.deps import (
    event_hub,
    queue_manager,
)
from .routers.deps import safe_filename as _safe_filename  # noqa: F401


@asynccontextmanager
async def lifespan(_: FastAPI):
    event_hub.bind_loop(asyncio.get_running_loop())
    queue_manager.start()
    yield
    queue_manager.stop()


app = FastAPI(title="HKSRT", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def no_cache_frontend(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


app.include_router(system_router)
app.include_router(projects_router)
app.include_router(subtitles_router)
app.include_router(hardsubs_router)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
def serve_index():
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.exists():
        return PlainTextResponse("Frontend not built yet.", status_code=404)
    return FileResponse(index_file)
