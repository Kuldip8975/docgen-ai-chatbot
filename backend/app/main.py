"""FastAPI application entry point:  uvicorn app.main:app --reload"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import router
from app.core.config import settings
from app.db import init_db
from app.documents.common import DocumentError
from app.llm import LLMUnavailable

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
for _noisy in ("httpx", "httpcore", "urllib3", "pinecone"):  # request URLs can carry secrets; keep them out of logs
    logging.getLogger(_noisy).setLevel(logging.WARNING)
logger = logging.getLogger("docgen")


def describe_database_url(url: str) -> str:
    """The shape of a connection string for troubleshooting: never the password, only a hint of the user."""
    import re

    m = re.match(r"^([\w+]+)://([^:@/]*)(?::[^@]*)?@(.*)$", url or "", re.S)
    if not m:
        return f"not a URL (length {len(url or '')}, starts with {url[:12]!r})"
    user = m.group(2)
    head, _, tail = user.partition(".")
    user_hint = head + ("." + tail[:3] + "*" * max(len(tail) - 3, 0) if tail else "  <- no '.<project-ref>' part")
    rest = m.group(3)
    hostport, _, db = rest.partition("/")
    return (f"scheme={m.group(1)!r} user={user_hint!r} host:port={hostport!r} database={db!r} "
            f"length={len(url)} newlines={url.count(chr(10))} at-signs={url.count('@')}")


@asynccontextmanager
async def lifespan(_: FastAPI):
    from app.auth import check_production_settings

    check_production_settings()
    try:
        init_db()
    except Exception:
        logger.error("Database connection failed. DATABASE_URL as received (password hidden): %s",
                     describe_database_url(settings.database_url))
        raise
    stop = None
    if settings.worker_mode == "embedded":
        from app.jobs import start_workers

        stop = start_workers(settings.worker_threads)
    logger.info("DocGen AI Chatbot ready (db=%s, workers=%s)", settings.database_url.split(":")[0], settings.worker_mode)
    yield
    if stop is not None:
        stop.set()


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan,
              description="Session-based multi-agent chatbot that analyses, edits and generates DOCX/PPTX/XLSX while preserving layout.")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=True,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["*"])


@app.middleware("http")
async def trusted_proxy(request: Request, call_next):
    """With PROXY_SECRET set, the API only answers the Cloudflare Pages proxy (health checks excepted)."""
    secret = settings.proxy_secret
    path = request.url.path
    if secret and path.startswith("/api/") and path != "/api/health":
        import hmac

        if not hmac.compare_digest(request.headers.get("x-proxy-secret", ""), secret):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        # x-visitor-ip survives reverse proxies (Caddy rewrites X-Forwarded-For) between Cloudflare and us
        forwarded = (request.headers.get("x-visitor-ip") or request.headers.get("x-forwarded-for", "")).split(",")[0].strip()
        if forwarded:
            request.scope["client"] = (forwarded, 0)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    import time
    import uuid

    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("request_id=%s %s %s failed", request_id, request.method, request.url.path)
        raise
    elapsed = (time.perf_counter() - start) * 1000
    if request.url.path.startswith("/api/"):
        logger.info("request_id=%s %s %s %s %.0fms", request_id, request.method, request.url.path, response.status_code, elapsed)
    response.headers["X-Request-ID"] = request_id
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    # Google's sign-in button checks the page origin, which "no-referrer" would hide
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if not request.url.path.startswith("/api/"):
        # the app shell: scripts only from us (and Google's sign-in), no plugins, no framing
        response.headers.setdefault("Content-Security-Policy", "; ".join([
            "default-src 'self'", "script-src 'self' https://accounts.google.com/gsi/client",
            "style-src 'self' 'unsafe-inline' https://accounts.google.com/gsi/style",
            "frame-src https://accounts.google.com/gsi/", "connect-src 'self' https://accounts.google.com/gsi/",
            "img-src 'self' data: https:", "media-src 'self' blob:", "font-src 'self' data:",
            "object-src 'none'", "base-uri 'self'", "form-action 'self'", "frame-ancestors 'none'"]))
    if settings.environment == "production":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.exception_handler(DocumentError)
async def document_error(_: Request, exc: DocumentError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(LLMUnavailable)
async def llm_error(_: Request, exc: LLMUnavailable):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


app.include_router(router)

# serve the built React app (frontend/dist) when present, for single-container deployment
_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if _dist.exists():
    app.mount("/assets", StaticFiles(directory=_dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        target = (_dist / path).resolve()
        if path and _dist in target.parents and target.is_file():
            return FileResponse(target)
        return FileResponse(_dist / "index.html")
