"""Durable background job queue stored in the database.

Workers claim jobs atomically: on PostgreSQL with `SELECT … FOR UPDATE SKIP LOCKED`
(many worker processes/hosts can share one queue without double-processing), on
SQLite with a guarded UPDATE. A claimed job holds a lease; if its worker dies, the
lease expires and the job returns to the queue. Failures retry with exponential
backoff up to `max_attempts`.

Run workers inside the API process (WORKER_MODE=embedded, default for development)
or as separate processes:  python -m app.worker
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import traceback
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, Optional

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import SessionLocal, engine
from app.models import FileAsset, Job

logger = logging.getLogger(__name__)
Handler = Callable[[Session, Job], None]
HANDLERS: Dict[str, Handler] = {}
_wake = threading.Event()


def handler(kind: str):
    def register(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn
    return register


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def enqueue(db: Session, kind: str, file_id: Optional[str] = None, payload: Optional[dict] = None) -> Job:
    job = Job(kind=kind, file_id=file_id, payload=payload or {})
    db.add(job)
    db.commit()
    _wake.set()
    return job


def claim(worker_id: str) -> Optional[str]:
    """Atomically take the next runnable job; returns its id."""
    now = utcnow()
    with SessionLocal() as db:
        if engine.dialect.name == "postgresql":
            row = db.execute(text("""
                UPDATE jobs SET status='running', locked_by=:w, locked_at=:now, attempts=attempts+1
                WHERE id = (SELECT id FROM jobs WHERE status='queued' AND run_after <= :now
                            ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
                RETURNING id"""), {"w": worker_id, "now": now}).first()
            db.commit()
            return row[0] if row else None
        candidate = db.scalar(select(Job.id).where(Job.status == "queued", Job.run_after <= now).order_by(Job.created_at).limit(1))
        if candidate is None:
            return None
        result = db.execute(update(Job).where(Job.id == candidate, Job.status == "queued")
                            .values(status="running", locked_by=worker_id, locked_at=now, attempts=Job.attempts + 1))
        db.commit()
        return candidate if result.rowcount == 1 else None


def recover_stale() -> int:
    """Requeue jobs whose worker stopped heartbeating (crashed, killed, redeployed)."""
    cutoff = utcnow() - timedelta(minutes=settings.job_lease_minutes)
    with SessionLocal() as db:
        n = db.execute(update(Job).where(Job.status == "running", Job.locked_at < cutoff)
                       .values(status="queued", locked_by=None)).rowcount
        db.commit()
    if n:
        logger.warning("Requeued %d stale job(s)", n)
    return n


def cleanup_stale_uploads(max_age_hours: int = 24) -> int:
    """Delete chunked uploads that were started but never completed (frees disk)."""
    from app.models import Upload
    from app.storage import storage

    cutoff = utcnow() - timedelta(hours=max_age_hours)
    with SessionLocal() as db:
        old = list(db.scalars(select(Upload).where(Upload.created_at < cutoff)))
        for up in old:
            storage.delete(up.temp_key)
            db.delete(up)
        db.commit()
    if old:
        logger.info("Removed %d abandoned upload(s)", len(old))
    return len(old)


def heartbeat(job_id: str) -> None:
    with SessionLocal() as db:
        db.execute(update(Job).where(Job.id == job_id).values(locked_at=utcnow()))
        db.commit()


def run_one(job_id: str) -> None:
    import app.ingest  # noqa: F401  make sure handlers are registered however run_one is reached

    with SessionLocal() as db:
        job = db.get(Job, job_id)
        fn = HANDLERS.get(job.kind)
        try:
            if fn is None:
                raise RuntimeError(f"no handler for job kind '{job.kind}'")
            fn(db, job)
            job.status, job.finished_at, job.last_error = "done", utcnow(), None
            db.commit()
        except Exception as exc:
            db.rollback()
            job = db.get(Job, job_id)
            job.last_error = f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=5)}"[:4000]
            permanent = getattr(exc, "permanent", False)
            if job.attempts >= job.max_attempts or permanent:
                job.status, job.finished_at = "failed", utcnow()
                if job.file_id:
                    f = db.get(FileAsset, job.file_id)
                    if f is not None:
                        f.status, f.error, f.stage = "failed", str(exc)[:1000], "Failed"
                logger.error("Job %s failed permanently: %s", job_id, exc)
            else:
                backoff = min(10 * 2 ** (job.attempts - 1), 600)
                job.status, job.locked_by, job.run_after = "queued", None, utcnow() + timedelta(seconds=backoff)
                if job.file_id:
                    f = db.get(FileAsset, job.file_id)
                    if f is not None:
                        f.stage = f"Retrying in {backoff}s ({exc.__class__.__name__})"
                logger.warning("Job %s attempt %d failed (%s); retry in %ss", job_id, job.attempts, exc, backoff)
            db.commit()


class Worker(threading.Thread):
    def __init__(self, stop: threading.Event, name: str):
        super().__init__(daemon=True, name=name)
        self.stop = stop
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{name}"

    def run(self) -> None:
        import app.ingest  # noqa: F401  register handlers

        logger.info("Worker %s started", self.worker_id)
        last_recover = datetime.min.replace(tzinfo=timezone.utc)
        while not self.stop.is_set():
            try:
                if utcnow() - last_recover > timedelta(minutes=1):
                    recover_stale()
                    cleanup_stale_uploads()
                    last_recover = utcnow()
                job_id = claim(self.worker_id)
                if job_id:
                    run_one(job_id)
                    continue
            except Exception:
                logger.exception("Worker loop error")
            _wake.wait(timeout=2.0)
            _wake.clear()


def start_workers(n: int) -> threading.Event:
    stop = threading.Event()
    for i in range(max(1, n)):
        Worker(stop, f"worker-{i}").start()
    return stop


def drain(max_jobs: int = 1000) -> int:
    """Process queued jobs synchronously (tests and scripts)."""
    import app.ingest  # noqa: F401

    done = 0
    while done < max_jobs:
        job_id = claim("drain")
        if not job_id:
            break
        run_one(job_id)
        done += 1
    return done
