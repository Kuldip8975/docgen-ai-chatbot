"""REST + Server-Sent Events API."""
from __future__ import annotations

import json
import time
from collections import defaultdict, deque
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import SessionLocal, get_db
from app.auth import (COOKIE, create_token, current_user, hash_password, set_auth_cookie, validate_credentials,
                      verify_google_credential, verify_password)
from app.models import ChatSession, FileAsset, Upload, User
from app.rag.embeddings import embeddings_provider
from app.rag.vector_store import get_vector_store
from app.services import (UploadError, chunk_count, delete_file, file_summary, finish_upload, ingest_upload_stream,
                          message_dict, run_turn, start_upload, write_chunk)
from app.storage import storage
from app.tools.web_search import web_provider

router = APIRouter(prefix="/api")


# ── simple per-client rate limit for the expensive endpoints ─────────────
_hits: Dict[str, deque] = defaultdict(deque)


def rate_limit(key: str, limit: int = 30, window: int = 60) -> None:
    now = time.monotonic()
    q = _hits[key]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Too many requests. Please wait a minute.")
    q.append(now)


def _session(db: Session, session_id: str, user: User) -> ChatSession:
    s = db.get(ChatSession, session_id)
    if s is None or s.user_id != user.id:  # 404, not 403: don't reveal other users' ids
        raise HTTPException(404, "Chat not found.")
    return s


def _file(db: Session, file_id: str, user: User) -> FileAsset:
    f = db.get(FileAsset, file_id)
    if f is None or f.session.user_id != user.id:
        raise HTTPException(404, "File not found.")
    return f


def _session_dict(s: ChatSession, full: bool = False, db: Optional[Session] = None) -> Dict[str, Any]:
    out = {"id": s.id, "title": s.title, "created_at": s.created_at.isoformat(), "updated_at": s.updated_at.isoformat()}
    if full:
        out["messages"] = [message_dict(db, m) for m in s.messages]
        out["files"] = [file_summary(f) for f in s.files]
    return out


# ── health ────────────────────────────────────────────────────────────────

@router.get("/health")
def health(db: Session = Depends(get_db)):
    from sqlalchemy import func

    from app.models import Job

    db.execute(select(1))
    jobs = dict(db.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    return {
        "status": "ok",
        "jobs": {k: jobs.get(k, 0) for k in ("queued", "running", "failed", "done")},
        "workers": settings.worker_mode,
        "llm": {"configured": bool(settings.groq_api_key), "model": settings.llm_model, "fast_model": settings.llm_fast_model},
        "embeddings": embeddings_provider(),
        "vector_store": "pinecone" if settings.pinecone_api_key else "local",
        "web_search": web_provider(),
        "database": "postgresql" if settings.database_url.startswith("postgresql") else "sqlite",
    }


# ── auth ──────────────────────────────────────────────────────────────────

class Credentials(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(max_length=200)
    name: Optional[str] = Field(default=None, max_length=120)


def _user_dict(u: User) -> Dict[str, Any]:
    return {"id": u.id, "email": u.email, "name": u.name}


@router.post("/auth/register", status_code=201)
def register(body: Credentials, response: Response, request: Request, db: Session = Depends(get_db)):
    rate_limit(f"auth:{request.client.host if request.client else 'anon'}", limit=10)
    email = validate_credentials(body.email, body.password)
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "An account with this email already exists.")
    user = User(email=email, name=(body.name or email.split("@")[0]).strip(), password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    token = create_token(user)
    set_auth_cookie(response, token)
    return {"user": _user_dict(user), "token": token}


@router.post("/auth/login")
def login(body: Credentials, response: Response, request: Request, db: Session = Depends(get_db)):
    rate_limit(f"auth:{request.client.host if request.client else 'anon'}", limit=10)
    user = db.scalar(select(User).where(User.email == (body.email or "").strip().lower()))
    # always run one bcrypt check, so response time doesn't reveal whether the email has an account
    hashed = user.password_hash if user is not None else _DUMMY_HASH
    if not verify_password(body.password, hashed) or user is None:
        raise HTTPException(401, "Wrong email or password.")
    token = create_token(user)
    set_auth_cookie(response, token)
    return {"user": _user_dict(user), "token": token}


_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


class GoogleCredential(BaseModel):
    credential: str = Field(min_length=20, max_length=5000)


@router.get("/auth/config")
def auth_config():
    """Public: which sign-in methods the login page should offer."""
    return {"google_client_id": settings.google_client_id or None}


@router.post("/auth/google")
def google_login(body: GoogleCredential, response: Response, request: Request, db: Session = Depends(get_db)):
    rate_limit(f"auth:{request.client.host if request.client else 'anon'}", limit=10)
    claims = verify_google_credential(body.credential)
    email = claims["email"].strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if user is None:  # first Google sign-in creates the account (no password: "!" never matches a bcrypt hash)
        user = User(email=email, name=(claims.get("name") or email.split("@")[0])[:120], password_hash="!")
        db.add(user)
        db.commit()
    token = create_token(user)
    set_auth_cookie(response, token)
    return {"user": _user_dict(user), "token": token}


@router.post("/auth/logout", status_code=204)
def logout(response: Response):
    response.delete_cookie(COOKIE, path="/")
    response.status_code = 204
    return response


@router.get("/auth/me")
def me(user: User = Depends(current_user)):
    return _user_dict(user)


# ── sessions ──────────────────────────────────────────────────────────────

class SessionIn(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)


@router.post("/sessions", status_code=201)
def create_session(body: SessionIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    s = ChatSession(title=(body.title or "New chat").strip() or "New chat", user_id=user.id)
    db.add(s)
    db.commit()
    return _session_dict(s)


@router.get("/sessions")
def list_sessions(db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = db.scalars(select(ChatSession).where(ChatSession.user_id == user.id).order_by(ChatSession.updated_at.desc()).limit(100))
    return [_session_dict(s) for s in rows]


@router.get("/sessions/{session_id}")
def get_session(session_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return _session_dict(_session(db, session_id, user), full=True, db=db)


@router.patch("/sessions/{session_id}")
def rename_session(session_id: str, body: SessionIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    s = _session(db, session_id, user)
    if body.title and body.title.strip():
        s.title = body.title.strip()
    db.commit()
    return _session_dict(s)


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    s = _session(db, session_id, user)
    for f in list(s.files):
        delete_file(db, f)
    db.delete(s)
    db.commit()
    return Response(status_code=204)


# ── files ─────────────────────────────────────────────────────────────────

@router.post("/sessions/{session_id}/files", status_code=201)
async def upload_files(session_id: str, request: Request, files: List[UploadFile] = File(...), db: Session = Depends(get_db),
                       user: User = Depends(current_user)):
    """Small/medium files in one request (streamed to disk). Large files: use /uploads."""
    rate_limit(user.id)
    s = _session(db, session_id, user)
    if len(files) > settings.max_files_per_message:
        raise HTTPException(400, f"Attach at most {settings.max_files_per_message} files at a time.")
    out, errors = [], []
    for upload in files:
        try:
            asset = await run_in_threadpool(ingest_upload_stream, db, s, upload.filename or "file", upload.file)
            out.append(file_summary(asset))
        except UploadError as exc:
            errors.append(str(exc))
    if not out and errors:
        raise HTTPException(400, " ".join(errors))
    return {"files": out, "errors": errors}


class UploadStart(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0)


@router.post("/sessions/{session_id}/uploads", status_code=201)
def create_upload(session_id: str, body: UploadStart, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Start a resumable chunked upload (any size up to MAX_UPLOAD_MB)."""
    rate_limit(user.id)
    s = _session(db, session_id, user)
    try:
        up = start_upload(db, s, body.filename, body.size)
    except UploadError as exc:
        raise HTTPException(400, str(exc))
    return {"upload_id": up.id, "chunk_size": up.chunk_size, "chunks": chunk_count(up)}


def _upload(db: Session, upload_id: str, user: User) -> Upload:
    up = db.get(Upload, upload_id)
    if up is None:
        raise HTTPException(404, "Upload not found.")
    _session(db, up.session_id, user)
    return up


@router.put("/uploads/{upload_id}/chunks/{index}")
async def put_chunk(upload_id: str, index: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Send one chunk as the raw request body. Re-sending a chunk is safe."""
    up = _upload(db, upload_id, user)
    # stream the body into a spooled buffer (spills to disk above 4 MB), then write at the chunk offset
    from tempfile import SpooledTemporaryFile

    buf = SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    async for part in request.stream():
        buf.write(part)
        if buf.tell() > up.chunk_size + 1:
            raise HTTPException(400, "Chunk too large.")
    buf.seek(0)
    try:
        received = await run_in_threadpool(write_chunk, db, up, index, buf)
    except UploadError as exc:
        raise HTTPException(400, str(exc))
    finally:
        buf.close()
    return {"received": received, "chunks": chunk_count(up)}


@router.get("/uploads/{upload_id}")
def upload_status(upload_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    up = _upload(db, upload_id, user)
    return {"upload_id": up.id, "received": up.received, "chunks": chunk_count(up), "chunk_size": up.chunk_size}


@router.post("/uploads/{upload_id}/complete", status_code=201)
def complete_upload(upload_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    up = _upload(db, upload_id, user)
    s = _session(db, up.session_id, user)
    try:
        asset = finish_upload(db, s, up)
    except UploadError as exc:
        raise HTTPException(400, str(exc))
    return file_summary(asset)


@router.get("/sessions/{session_id}/files")
def list_files(session_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Lightweight polling endpoint for processing progress."""
    s = _session(db, session_id, user)
    return [file_summary(f) for f in s.files]


@router.get("/files/{file_id}")
def get_file(file_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    f = _file(db, file_id, user)
    return {**file_summary(f), "analysis": f.analysis}


@router.get("/files/{file_id}/download")
def download_file(file_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    f = _file(db, file_id, user)
    path = storage.path(f.storage_key)
    if not path.is_file():  # hosts with temporary disks (e.g. free Hugging Face Spaces) lose files on restart
        raise HTTPException(410, "This file is no longer stored on the server. Please upload or generate it again.")
    return FileResponse(path, media_type=f.mime_type, filename=f.filename,
                        headers={"X-Content-Type-Options": "nosniff"})


@router.delete("/files/{file_id}", status_code=204)
def remove_file(file_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    delete_file(db, _file(db, file_id, user))
    db.commit()
    return Response(status_code=204)


# ── messages (agent run, streamed) ───────────────────────────────────────

class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=8000)
    attachments: List[str] = Field(default_factory=list, max_length=10)
    stream: bool = True


@router.post("/sessions/{session_id}/messages")
def send_message(session_id: str, body: MessageIn, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    rate_limit(user.id)
    s = _session(db, session_id, user)
    owned = {f.id for f in s.files}
    bad = [a for a in body.attachments if a not in owned]
    if bad:
        raise HTTPException(400, "Attachments must be files uploaded to this chat.")

    def events():
        # own DB session: the request-scoped one may close before streaming ends
        local = SessionLocal()
        try:
            session = local.get(ChatSession, session_id)
            for event in run_turn(local, session, body.content.strip(), body.attachments):
                yield f"data: {json.dumps(event, default=str)}\n\n"
        finally:
            local.close()
        yield "data: {\"type\": \"done\"}\n\n"

    if not body.stream:
        last = None
        for chunk in events():
            payload = json.loads(chunk[6:])
            if payload.get("type") == "message":
                last = payload["message"]
        return last
    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
