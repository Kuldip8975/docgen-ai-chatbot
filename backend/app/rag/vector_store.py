"""Vector storage behind one small interface.

PineconeStore uses LangChain's PineconeVectorStore on a serverless index (created
on first use). Every chat session gets its own Pinecone namespace, so retrieval is
isolated per session. Chunk ids are "{file_id}#{n}", which lets a file's vectors be
deleted by id. LocalStore (NumPy memmap + SQLite, on disk) is used when no Pinecone key is configured.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

from langchain_core.documents import Document

from app.core.config import settings
from app.rag.embeddings import get_embeddings


class VectorStore(Protocol):
    name: str

    def add(self, namespace: str, docs: List[Document], ids: List[str]) -> None: ...
    def search(self, namespace: str, query: str, k: int, file_ids: Optional[List[str]] = None) -> List[Tuple[Document, float]]: ...
    def delete(self, namespace: str, ids: List[str]) -> None: ...


class PineconeStore:
    name = "pinecone"

    def __init__(self):
        from langchain_pinecone import PineconeVectorStore
        from pinecone import Pinecone, ServerlessSpec

        self.embeddings = get_embeddings()
        pc = Pinecone(api_key=settings.pinecone_api_key)
        if settings.pinecone_index not in pc.list_indexes().names():
            pc.create_index(
                name=settings.pinecone_index,
                dimension=settings.embedding_dimension,
                metric="cosine",
                spec=ServerlessSpec(cloud=settings.pinecone_cloud, region=settings.pinecone_region),
            )
        self.index = pc.Index(settings.pinecone_index)
        self._store_cls = PineconeVectorStore

    def _store(self, namespace: str):
        return self._store_cls(index=self.index, embedding=self.embeddings, namespace=namespace, text_key="text")

    def add(self, namespace, docs, ids):
        if docs:
            self._store(namespace).add_documents(docs, ids=ids, batch_size=64)

    def search(self, namespace, query, k, file_ids=None):
        flt = {"file_id": {"$in": file_ids}} if file_ids else None
        return self._store(namespace).similarity_search_with_score(query, k=k, filter=flt)

    def delete(self, namespace, ids):
        ids = list(ids)
        for i in range(0, len(ids), 1000):  # Pinecone deletes at most 1000 ids per call
            self.index.delete(ids=ids[i:i + 1000], namespace=namespace)

    def delete_file(self, namespace, file_id):
        pass  # done by id in retrieval.remove_file


class LocalStore:
    """Development/offline vector store that scales to millions of chunks.

    Vectors are appended to one float32 file per namespace and searched through a
    memory map in 50k-row blocks (bounded RAM, vectorised NumPy dot products);
    ids, text and metadata live in SQLite. Deletes are tombstones. Production uses
    Pinecone; this keeps local runs and tests fast without any external service."""

    name = "local"
    BLOCK = 50_000

    def __init__(self, root: Path):
        import sqlite3

        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.embeddings = get_embeddings()
        self.dim = settings.embedding_dimension
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(root / "meta.sqlite"), check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS items (ns TEXT, id TEXT, row INTEGER, file_id TEXT, text TEXT,
                           meta TEXT, deleted INTEGER DEFAULT 0, PRIMARY KEY (ns, id))""")
        self.db.execute("CREATE INDEX IF NOT EXISTS ix_items_file ON items (ns, file_id)")
        self.db.commit()

    def _vec_path(self, namespace: str) -> Path:
        import hashlib

        return self.root / f"{hashlib.sha1(namespace.encode()).hexdigest()[:20]}.f32"

    def add(self, namespace, docs, ids):
        import numpy as np

        if not docs:
            return
        vectors = np.asarray(self.embeddings.embed_documents([d.page_content for d in docs]), dtype=np.float32)
        # store unit vectors: search is then a plain dot product (no per-query norms)
        vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)
        with self.lock:
            path = self._vec_path(namespace)
            first = (path.stat().st_size // (4 * self.dim)) if path.exists() else 0
            with open(path, "ab") as f:
                f.write(vectors.tobytes())
            self.db.executemany(
                "INSERT OR REPLACE INTO items (ns, id, row, file_id, text, meta, deleted) VALUES (?, ?, ?, ?, ?, ?, 0)",
                [(namespace, i, first + k, d.metadata.get("file_id"), d.page_content, json.dumps(d.metadata))
                 for k, (i, d) in enumerate(zip(ids, docs))])
            self.db.commit()

    def search(self, namespace, query, k, file_ids=None):
        import numpy as np

        path = self._vec_path(namespace)
        if not path.exists():
            return []
        q = np.asarray(self.embeddings.embed_query(query), dtype=np.float32)
        q /= np.linalg.norm(q) or 1.0
        mm = np.memmap(path, dtype=np.float32, mode="r").reshape(-1, self.dim)
        best_rows, best_scores = np.empty(0, np.int64), np.empty(0, np.float32)
        with self.lock:
            if file_ids:
                sql = f"SELECT row FROM items WHERE ns = ? AND deleted = 0 AND file_id IN ({','.join('?' * len(file_ids))})"
                rows = np.fromiter((r[0] for r in self.db.execute(sql, [namespace, *file_ids])), dtype=np.int64)
                allowed = None
            else:
                # whole namespace: only the (few) tombstoned and replaced rows need masking
                live = np.fromiter((r[0] for r in self.db.execute(
                    "SELECT row FROM items WHERE ns = ? AND deleted = 0", [namespace])), dtype=np.int64)                     if self.db.execute("SELECT count(*) FROM items WHERE ns = ?", [namespace]).fetchone()[0] != mm.shape[0] else None
                rows = np.arange(mm.shape[0]) if live is None else live
                allowed = None if live is None else live
        if rows.size == 0:
            return []
        rows.sort()
        if allowed is None and not file_ids:
            allowed_mask = None
        else:
            allowed_mask = np.zeros(mm.shape[0], dtype=bool)
            allowed_mask[rows] = True
        if rows.size > 0.5 * mm.shape[0]:
            # most rows are wanted: stream the file sequentially (fast) and mask the rest
            allowed = allowed_mask
            for start in range(0, mm.shape[0], self.BLOCK * 4):
                scores = mm[start:start + self.BLOCK * 4] @ q
                if allowed is not None:
                    scores[~allowed[start:start + scores.size]] = -np.inf
                take = min(k, scores.size)
                top = np.argpartition(-scores, take - 1)[:take]
                best_rows = np.concatenate([best_rows, top + start])
                best_scores = np.concatenate([best_scores, scores[top]])
        else:
            for start in range(0, rows.size, self.BLOCK):
                block = rows[start:start + self.BLOCK]
                scores = mm[block] @ q
                take = min(k, scores.size)
                top = np.argpartition(-scores, take - 1)[:take]
                best_rows = np.concatenate([best_rows, block[top]])
                best_scores = np.concatenate([best_scores, scores[top]])
        order = np.argsort(-best_scores)[:k]
        del mm
        out = []
        with self.lock:
            for idx in order:
                r = self.db.execute("SELECT text, meta FROM items WHERE ns = ? AND row = ? AND deleted = 0",
                                    (namespace, int(best_rows[idx]))).fetchone()
                if r:
                    out.append((Document(page_content=r[0], metadata=json.loads(r[1])), float(best_scores[idx])))
        return out

    def delete(self, namespace, ids):
        ids = list(ids)
        with self.lock:
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                self.db.execute(f"UPDATE items SET deleted = 1 WHERE ns = ? AND id IN ({','.join('?' * len(part))})", [namespace, *part])
            self.db.commit()

    def delete_file(self, namespace, file_id):
        with self.lock:
            self.db.execute("UPDATE items SET deleted = 1 WHERE ns = ? AND file_id = ?", (namespace, file_id))
            self.db.commit()


_store: Optional[VectorStore] = None


def get_vector_store() -> VectorStore:
    global _store
    if _store is None:
        if settings.pinecone_api_key:
            _store = PineconeStore()
        else:
            _store = LocalStore(Path(settings.file_storage_dir).parent / "vectors")
    return _store


def reset_vector_store() -> None:
    global _store
    _store = None
