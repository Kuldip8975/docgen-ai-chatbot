"""Index uploaded files into the vector store and retrieve cited passages."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.core.config import settings
from app.rag.vector_store import get_vector_store

logger = logging.getLogger(__name__)


def index_file(session_id: str, file_id: str, filename: str, text: str) -> int:
    splitter = RecursiveCharacterTextSplitter(chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap)
    chunks = [c for c in splitter.split_text(text or "") if c.strip()]
    docs = [Document(page_content=c, metadata={"file_id": file_id, "filename": filename, "chunk": i, "session_id": session_id})
            for i, c in enumerate(chunks)]
    get_vector_store().add(session_id, docs, [f"{file_id}#{i}" for i in range(len(docs))])
    return len(docs)


def remove_file(session_id: str, file_id: str, chunk_count: int) -> None:
    store = get_vector_store()
    if hasattr(store, "delete_file") and store.name == "local":
        store.delete_file(session_id, file_id)
        return
    step = 5000
    for start in range(0, chunk_count, step):  # never build one giant id list
        store.delete(session_id, [f"{file_id}#{i}" for i in range(start, min(start + step, chunk_count))])


def retrieve(session_id: str, query: str, k: Optional[int] = None, file_ids: Optional[List[str]] = None,
             min_score: float = 0.25) -> List[Dict[str, Any]]:
    """Top passages for `query` from this session's documents, as citation-ready sources."""
    try:
        from app.rag.embeddings import interactive

        with interactive():  # a user is waiting: don't sit in long rate-limit backoffs
            hits = get_vector_store().search(session_id, query, k or settings.retrieval_k, file_ids)
    except Exception as exc:  # vector DB outage must not break the chat
        logger.warning("Retrieval failed: %s", exc)
        return []
    sources = []
    for doc, score in hits:
        if score < min_score:
            continue
        sources.append({
            "type": "document",
            "title": doc.metadata.get("filename"),
            "file_id": doc.metadata.get("file_id"),
            "chunk": doc.metadata.get("chunk"),
            "score": round(float(score), 3),
            "text": doc.page_content,
        })
    return sources
