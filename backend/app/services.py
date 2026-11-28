"""Application services: file ingestion and running the agent graph for a chat turn."""
from __future__ import annotations

import logging
import mimetypes
from typing import Any, BinaryIO, Dict, Iterator, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.graph import get_graph
from app.core.config import settings
from app.documents.analyzer import analyze, extract_text
from app.documents.common import ALL_SUPPORTED, MIME_TYPES, DocumentError
from app.models import ChatSession, Dataset, FileAsset, Job, Message, Upload
from app.rag.retrieval import index_file, remove_file
from app.storage import safe_filename, sha256, storage

logger = logging.getLogger(__name__)


class UploadError(ValueError):
    pass


def file_summary(f: FileAsset) -> Dict[str, Any]:
    return {
        "id": f.id, "filename": f.filename, "ext": f.ext, "kind": f.kind, "size": f.size,
        "version": f.version, "parent_id": f.parent_id, "indexed_chunks": f.indexed_chunks,
        "status": f.status, "stage": f.stage, "progress": f.progress, "error": f.error,
        "created_at": f.created_at.isoformat() if f.created_at else None,
        "summary": (f.analysis or {}).get("summary"),
        "validation": f.validation,
        "datasets": [{"table": d.table_name, "rows": d.row_count, "columns": len(d.columns), "sheet": d.sheet} for d in f.datasets],
    }


def _check_name(filename: str) -> tuple[str, str]:
    name = safe_filename(filename)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALL_SUPPORTED:
        raise UploadError(f"'{name}': unsupported type. Allowed: {', '.join(sorted(ALL_SUPPORTED))}.")
    return name, ext


def _register(db: Session, session: ChatSession, name: str, ext: str, key: str, size: int) -> FileAsset:
    """Create the file record and queue its ingestion job (one transaction)."""
    if size == 0:
        storage.delete(key)
        raise UploadError(f"'{name}' is empty.")
    asset = FileAsset(session_id=session.id, kind="upload", filename=name, ext=ext,
                      mime_type=MIME_TYPES.get(ext) or mimetypes.guess_type(name)[0] or "application/octet-stream",
                      size=size, storage_key=key, status="queued", stage="Waiting for a worker", progress=0)
    try:
        db.add(asset)
        db.flush()
        db.add(Job(kind="ingest", file_id=asset.id))
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(key)  # compensating delete: no orphan bytes
        raise
    wake_workers()
    return asset


def ingest_upload_stream(db: Session, session: ChatSession, filename: str, stream: BinaryIO) -> FileAsset:
    """Single-request upload: stream to disk (never fully in RAM), then queue processing."""
    name, ext = _check_name(filename)
    limit = settings.max_direct_upload_mb * 1024 * 1024
    try:
        key, size = storage.put_stream(stream, ext, limit)
    except ValueError as exc:
        raise UploadError(f"'{name}' is larger than {settings.max_direct_upload_mb} MB; use chunked upload.") from exc
    return _register(db, session, name, ext, key, size)


def ingest_upload(db: Session, session: ChatSession, filename: str, data: bytes) -> FileAsset:
    import io

    return ingest_upload_stream(db, session, filename, io.BytesIO(data))


# ── resumable chunked uploads (large files) ──────────────────────────────

def start_upload(db: Session, session: ChatSession, filename: str, size: int) -> Upload:
    name, ext = _check_name(filename)
    if size <= 0:
        raise UploadError(f"'{name}' is empty.")
    if size > settings.max_upload_mb * 1024 * 1024:
        raise UploadError(f"'{name}' is larger than {settings.max_upload_mb} MB.")
    up = Upload(session_id=session.id, filename=name, ext=ext, size=size,
                chunk_size=settings.upload_chunk_mb * 1024 * 1024, received=[], temp_key="")
    db.add(up)
    db.flush()
    up.temp_key = f"tmp/uploads/{up.id}.part"
    path = storage.path(up.temp_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:  # pre-size the file so chunks can land in any order
        fh.truncate(size)
    db.commit()
    return up


def chunk_count(up: Upload) -> int:
    return (up.size + up.chunk_size - 1) // up.chunk_size


def write_chunk(db: Session, up: Upload, index: int, stream: BinaryIO) -> int:
    total = chunk_count(up)
    if not 0 <= index < total:
        raise UploadError(f"Chunk {index} is out of range (0-{total - 1}).")
    expected = min(up.chunk_size, up.size - index * up.chunk_size)
    written = 0
    with open(storage.path(up.temp_key), "r+b") as fh:
        fh.seek(index * up.chunk_size)
        while written < expected + 1:
            block = stream.read(min(1024 * 1024, expected + 1 - written))
            if not block:
                break
            written += len(block)
            if written > expected:
                raise UploadError(f"Chunk {index} is larger than {expected} bytes.")
            fh.write(block)
    if written != expected:
        raise UploadError(f"Chunk {index} is incomplete ({written}/{expected} bytes); please resend it.")
    # idempotent: re-sending a chunk just overwrites the same bytes
    up.received = sorted(set(up.received or []) | {index})
    db.commit()
    return len(up.received)


def finish_upload(db: Session, session: ChatSession, up: Upload) -> FileAsset:
    missing = sorted(set(range(chunk_count(up))) - set(up.received or []))
    if missing:
        raise UploadError(f"Missing chunks: {missing[:20]}{'…' if len(missing) > 20 else ''}")
    key = storage.adopt(up.temp_key, up.ext)
    name, ext, size = up.filename, up.ext, up.size
    db.delete(up)
    db.flush()
    return _register(db, session, name, ext, key, size)


def wake_workers() -> None:
    from app.jobs import _wake

    _wake.set()


def delete_file(db: Session, asset: FileAsset) -> None:
    if asset.indexed_chunks:
        try:
            remove_file(asset.session_id, asset.id, asset.indexed_chunks)
        except Exception as exc:
            logger.warning("Vector cleanup failed: %s", exc)
    storage.delete(asset.storage_key)
    storage.delete(f"datasets/{asset.id}")
    db.delete(asset)


class GraphServices:
    """What the agents may do with storage (see agents.nodes.Services)."""

    def __init__(self, db: Session, session: ChatSession):
        self.db, self.session = db, session

    def _asset(self, file_id: str) -> FileAsset:
        asset = self.db.get(FileAsset, file_id)
        if asset is None or asset.session_id != self.session.id:
            raise DocumentError("File not found in this chat.")
        return asset

    def datasets(self) -> List[Dict[str, Any]]:
        rows = self.db.scalars(select(Dataset).where(Dataset.session_id == self.session.id).order_by(Dataset.created_at))
        out = []
        for d in rows:
            if d.file.status != "ready":
                continue
            out.append({"table": d.table_name, "rows": d.row_count, "columns": d.columns, "sample": d.sample,
                        "filename": d.file.filename, "sheet": d.sheet, "path": storage.path(d.storage_key)})
        return out

    def query(self, sql: str):
        from app.data.engine import run_query

        return run_query({d["table"]: d["path"] for d in self.datasets()}, sql)

    def content_summary(self, file_id: str) -> Dict[str, Any]:
        """Structured notes over the whole document, computed once and cached on the file."""
        from app.summarize import summarize_document

        asset = self._asset(file_id)
        cached = (asset.analysis or {}).get("content_summary")
        if cached and cached.get("notes"):
            return cached
        result = summarize_document(storage.path(asset.storage_key), asset.ext, asset.filename)
        asset.analysis = {**(asset.analysis or {}), "content_summary": result}  # new dict: JSON column change
        self.db.commit()
        return result

    def file_bytes(self, file_id: str) -> bytes:
        asset = self._asset(file_id)
        try:
            return storage.get(asset.storage_key)
        except FileNotFoundError:
            raise DocumentError(f"'{asset.filename}' is no longer stored on the server (it was lost in a restart). "
                                "Please upload it again.") from None

    def file_analysis(self, file_id: str) -> Dict[str, Any]:
        asset = self._asset(file_id)
        if asset.analysis is None:
            asset.analysis = analyze(storage.get(asset.storage_key), asset.ext)
        return asset.analysis

    def save_output(self, data, ext, filename, parent_id, analysis, validation, new_version: bool = True) -> Dict[str, Any]:
        """Store an agent output. Edits become the next version of their parent; generated
        documents start at version 1 and keep the template as their parent (lineage)."""
        parent = self._asset(parent_id) if parent_id else None
        version = (parent.version + 1) if (parent is not None and new_version) else 1
        key = storage.put(data, ext)
        asset = FileAsset(session_id=self.session.id, kind="generated", filename=safe_filename(filename, f"document.{ext}"),
                          ext=ext, mime_type=MIME_TYPES[ext], size=len(data), sha256=sha256(data), storage_key=key,
                          parent_id=parent_id, version=version, analysis=analysis, validation=validation)
        try:
            self.db.add(asset)
            self.db.flush()
            try:
                from app.rag.embeddings import interactive

                with interactive():  # inside the chat request: fail fast, the file itself is already saved
                    asset.indexed_chunks = index_file(self.session.id, asset.id, asset.filename, extract_text(data, ext))
            except Exception as exc:
                logger.warning("Indexing generated file failed: %s", exc)
            self.db.commit()
        except Exception:
            self.db.rollback()
            storage.delete(key)
            raise
        return file_summary(asset)


def _title_from(text: str) -> str:
    words = " ".join(text.split())[:60]
    return words + ("…" if len(text) > 60 else "") if words else "New chat"


def run_turn(db: Session, session: ChatSession, content: str, attachment_ids: List[str]) -> Iterator[Dict[str, Any]]:
    """Run one chat turn through the agent graph, yielding progress events.

    Events: {"type": "step", ...} for each agent step, then {"type": "message", "message": ...}.
    """
    history = [{"role": m.role, "content": m.content} for m in session.messages][-settings.history_messages:]
    # only files of THIS chat can be attached (ids from other chats/users are dropped, never looked up)
    own = set(db.scalars(select(FileAsset.id).where(FileAsset.session_id == session.id)))
    attachment_ids = [i for i in dict.fromkeys(attachment_ids or []) if i in own]
    user_msg = Message(session_id=session.id, role="user", content=content, meta={"attachments": attachment_ids})
    db.add(user_msg)
    if session.title == "New chat":
        session.title = _title_from(content)
    db.commit()
    yield {"type": "user_message", "message": message_dict(db, user_msg)}

    files = [file_summary(f) for f in db.scalars(select(FileAsset).where(FileAsset.session_id == session.id).order_by(FileAsset.created_at))]
    state = {"session_id": session.id, "user_message": content, "history": history, "files": files,
             "attachments": attachment_ids, "trace": []}
    services = GraphServices(db, session)
    state["datasets"] = [{k: v for k, v in d.items() if k != "path"} for d in services.datasets()]
    config = {"configurable": {"services": services}, "recursion_limit": 30}

    trace: List[Dict[str, Any]] = []
    final: Dict[str, Any] = {}
    try:
        for update in get_graph().stream(state, config, stream_mode="updates"):
            for node, delta in update.items():
                if not delta:
                    continue
                final.update({k: v for k, v in delta.items() if k != "trace"})
                for step in delta.get("trace") or []:
                    trace.append(step)
                    yield {"type": "step", "node": node, **step}
    except Exception as exc:  # last line of defence: the user always gets a reply
        logger.exception("Agent graph failed")
        final["reply"] = f"Something went wrong while processing your request ({type(exc).__name__}). Please try again."

    sources = []
    for s in final.get("sources") or []:
        item = {k: s.get(k) for k in ("id", "type", "title", "url", "file_id", "chunk", "score")} | {"snippet": (s.get("text") or "")[:300]}
        if s.get("type") == "summary":
            item["snippet"] = f"Whole-document notes ({s.get('engine')})"
        if s.get("type") == "data":  # keep the SQL and a preview of the result for traceability
            item |= {"sql": s.get("sql"), "columns": s.get("columns"), "rows": (s.get("rows") or [])[:50],
                     "row_count": s.get("row_count"), "elapsed_ms": s.get("elapsed_ms"), "snippet": s.get("sql")}
        sources.append(item)
    assistant = Message(session_id=session.id, role="assistant", content=final.get("reply") or "Done.",
                        meta={"artifacts": final.get("artifacts") or [], "sources": sources, "trace": trace,
                              "intent": (final.get("route") or {}).get("intent"), "validation": final.get("validation")})
    db.add(assistant)
    db.commit()
    yield {"type": "message", "message": message_dict(db, assistant)}


def message_dict(db: Session, m: Message) -> Dict[str, Any]:
    meta = dict(m.meta or {})
    ids = (meta.get("attachments") or []) + (meta.get("artifacts") or [])
    by_id = {f.id: f for f in db.scalars(select(FileAsset).where(FileAsset.id.in_(ids), FileAsset.session_id == m.session_id))} if ids else {}
    meta["attachment_files"] = [file_summary(by_id[i]) for i in meta.get("attachments") or [] if i in by_id]
    meta["artifact_files"] = [file_summary(by_id[i]) for i in meta.get("artifacts") or [] if i in by_id]
    return {"id": m.id, "role": m.role, "content": m.content, "meta": meta,
            "created_at": m.created_at.isoformat() if m.created_at else None}
