"""Ingestion job: make an uploaded file usable by the agents.

  1. verify      checksum, magic bytes, zip-bomb / macro checks
  2. analyze     full layout analysis for DOCX/PPTX/XLSX templates (size-capped)
  3. datasets    CSV/TSV/JSON/JSONL/Parquet/XLSX → Parquet + profile (DuckDB, out-of-core)
  4. index       stream text → chunks → embeddings in batches → vector store

Indexing is resumable: chunk ids are deterministic ("{file_id}#{n}") and progress is
committed after every batch, so a retry continues where the last attempt stopped.
"""
from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path
from typing import List

from langchain_core.documents import Document
from sqlalchemy.orm import Session

from app.core.config import settings
from app.data.engine import TABULAR_TYPES, QueryError, convert_to_parquet, table_name_for
from app.documents.analyzer import analyze
from app.documents.common import SUPPORTED_TEMPLATE_TYPES, DocumentError, check_ooxml_package
from app.jobs import handler, heartbeat
from app.models import Dataset, FileAsset, Job
from app.rag.stream_text import iter_chunks, iter_text
from app.rag.vector_store import get_vector_store
from app.storage import sha256_file, storage

logger = logging.getLogger(__name__)
EMBED_BATCH = 64
TEXT_TYPES = {"pdf", "txt", "md", "docx", "pptx"}


class PermanentError(Exception):
    """Bad input: retrying cannot help."""

    permanent = True


class Progress:
    """Throttled progress writer (at most ~1 DB write per second) that also renews the job lease."""

    def __init__(self, db: Session, f: FileAsset, job: Job, start: int, end: int):
        self.db, self.f, self.job, self.start, self.end = db, f, job, start, end
        self.last = 0.0

    def __call__(self, stage: str, fraction: float = 0.0, force: bool = False) -> None:
        now = time.time()
        if not force and now - self.last < 1.0:
            return
        self.last = now
        self.f.stage = stage
        self.f.progress = int(self.start + (self.end - self.start) * max(0.0, min(fraction, 1.0)))
        self.db.commit()
        heartbeat(self.job.id)


def _verify(f: FileAsset, path: Path) -> None:
    if f.ext in ("docx", "pptx", "xlsx"):
        try:
            check_ooxml_package(path)
        except DocumentError as exc:
            raise PermanentError(str(exc)) from exc
    elif f.ext == "pdf":
        with open(path, "rb") as fh:
            if not fh.read(5).startswith(b"%PDF"):
                raise PermanentError("Not a valid PDF file.")
    elif f.ext == "parquet":
        with open(path, "rb") as fh:
            if fh.read(4) != b"PAR1":
                raise PermanentError("Not a valid Parquet file.")


def _datasets(db: Session, f: FileAsset, path: Path, progress: Progress) -> List[Dataset]:
    for old in list(f.datasets):  # a retry replaces partial results
        db.delete(old)
    db.flush()
    out_key = f"datasets/{f.id}"
    out_dir = storage.path(out_key)
    shutil.rmtree(out_dir, ignore_errors=True)
    try:
        tables = convert_to_parquet(path, f.ext, out_dir, progress=lambda s: progress(s, 0.5))
    except QueryError as exc:
        raise PermanentError(str(exc)) from exc
    taken = {d.table_name for d in db.query(Dataset).filter(Dataset.session_id == f.session_id)}
    created = []
    for t in tables:
        name = table_name_for(f.filename, t.sheet if f.ext == "xlsx" and len(tables) > 1 else None, taken)
        taken.add(name)
        ds = Dataset(file_id=f.id, session_id=f.session_id, table_name=name, sheet=t.sheet,
                     storage_key=f"{out_key}/{t.parquet.name}", row_count=t.row_count, columns=t.columns, sample=t.sample)
        db.add(ds)
        created.append(ds)
    db.commit()
    return created


def data_card(ds: Dataset, filename: str) -> str:
    cols = ", ".join(f"{c['name']} ({c['type']}{', ' + str(c['min']) + '…' + str(c['max']) if c.get('min') is not None else ''})" for c in ds.columns[:40])
    return (f"Dataset table '{ds.table_name}' from file {filename}" + (f", sheet {ds.sheet}" if ds.sheet else "") +
            f": {ds.row_count:,} rows. Columns: {cols}. Query it with SQL for totals, filters and trends.")


def _index(db: Session, f: FileAsset, path: Path, progress: Progress, extra: List[str]) -> None:
    store = get_vector_store()
    start_at = f.indexed_chunks  # resume point
    batch_docs: List[Document] = []
    batch_ids: List[str] = []
    n = 0

    def flush() -> None:
        nonlocal batch_docs, batch_ids
        if batch_docs:
            store.add(f.session_id, batch_docs, batch_ids)
            f.indexed_chunks = n
            db.commit()
            batch_docs, batch_ids = [], []

    def chunks():
        for card in extra:
            yield card, 0.0
        if f.ext in TEXT_TYPES:
            yield from iter_chunks(iter_text(path, f.ext), settings.chunk_size, settings.chunk_overlap)

    for text, fraction in chunks():
        if n >= start_at:
            batch_docs.append(Document(page_content=text, metadata={"file_id": f.id, "filename": f.filename, "chunk": n, "session_id": f.session_id}))
            batch_ids.append(f"{f.id}#{n}")
        n += 1
        if len(batch_docs) >= EMBED_BATCH:
            flush()
        progress(f"Indexing for search: {n:,} chunks", fraction)
    flush()
    f.indexed_chunks = n
    db.commit()


@handler("ingest")
def process_file(db: Session, job: Job) -> None:
    f = db.get(FileAsset, job.file_id)
    if f is None:
        return  # file deleted meanwhile
    path = storage.path(f.storage_key)
    t0 = time.time()
    f.status, f.error = "processing", None
    progress = Progress(db, f, job, 0, 10)
    progress("Verifying file", 0, force=True)

    if not f.sha256:
        f.sha256 = sha256_file(path)
    _verify(f, path)

    if f.ext in SUPPORTED_TEMPLATE_TYPES:
        limit_mb = 8 if f.ext == "xlsx" else settings.max_template_analysis_mb
        if f.size <= limit_mb * 1024 * 1024:
            progress("Analyzing layout and formatting", 0.5, force=True)
            try:
                f.analysis = analyze(path, f.ext)
            except DocumentError as exc:
                raise PermanentError(str(exc)) from exc
        else:
            f.analysis = {"file_type": f.ext, "summary": {"large_file": True},
                          "note": f"Larger than {limit_mb} MB: treated as data/knowledge, not as a layout template."}
        db.commit()

    if f.ext == "pdf":
        try:
            f.analysis = analyze(path, "pdf")
            db.commit()
        except Exception as exc:  # layout facts are optional for knowledge files
            logger.info("PDF analysis failed for %s: %s", f.filename, exc)

    cards: List[str] = []
    if f.ext in TABULAR_TYPES:
        progress.start, progress.end = 10, 70
        progress("Converting to Parquet (DuckDB)", 0, force=True)
        datasets = _datasets(db, f, path, progress)
        cards = [data_card(d, f.filename) for d in datasets]
        if f.analysis is None:
            f.analysis = {"file_type": f.ext, "summary": {"tables": len(datasets), "rows": sum(d.row_count for d in datasets)}}
        db.commit()

    progress.start, progress.end = (70 if f.ext in TABULAR_TYPES else 10), 99
    progress("Indexing for search", 0, force=True)
    _index(db, f, path, progress, cards)

    f.status, f.stage, f.progress = "ready", f"Ready in {time.time() - t0:.1f}s", 100
    db.commit()
    logger.info("Ingested %s (%s bytes, %s chunks) in %.1fs", f.filename, f"{f.size:,}", f.indexed_chunks, time.time() - t0)
