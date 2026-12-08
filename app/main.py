"""FastAPI application factory: routers, exception handlers, logging middleware, static web UI."""

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.body_limit import MULTIPART_OVERHEAD_BYTES, UploadBodyLimitMiddleware
from app.config import get_settings
from app.errors import register_exception_handlers
from app.logging import RequestIdMiddleware, configure_logging
from app.routers import ask, documents, health

settings = get_settings()
configure_logging(settings.log_level)
if not settings.api_key:
    # One shared key is the only access control; without it, anyone who can reach
    # the server can read, upload, delete and ask over every document.
    logging.getLogger("askdocs").warning(
        "API_KEY is not set: the documents and ask routes are open to anyone who can "
        "reach this server. Set API_KEY before exposing it beyond localhost."
    )

app = FastAPI(title="askdocs")
app.add_middleware(
    UploadBodyLimitMiddleware,
    path="/documents",
    max_body_bytes=settings.max_upload_mb * 1024 * 1024 + MULTIPART_OVERHEAD_BYTES,
)
# Added last, so it runs outermost and its request id covers every response, a 413 included.
app.add_middleware(RequestIdMiddleware)
register_exception_handlers(app)

app.include_router(health.router)
app.include_router(documents.router)
app.include_router(ask.router)

_WEB_DIR = Path(__file__).resolve().parent.parent / "web"

if _WEB_DIR.is_dir():
    app.mount("/web", StaticFiles(directory=_WEB_DIR), name="web")

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(_WEB_DIR / "index.html")
