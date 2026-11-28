"""File byte storage.

Files live under opaque keys (never the user's filename), so a hostile filename
cannot reach outside the storage root. Everything is streamed: uploads are written
chunk by chunk, finished uploads are *moved* into place (no copy), and downloads are
served from the path, so file size is bounded by disk, not RAM.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import BinaryIO, Iterator

from app.core.config import settings

_SAFE = re.compile(r"[^A-Za-z0-9._ -]+")
_KEY = re.compile(r"[a-z0-9_]+(?:/[a-z0-9_.-]+)+")
CHUNK = 1024 * 1024


def safe_filename(name: str, default: str = "file") -> str:
    name = Path(name or "").name  # drop any directory part
    name = _SAFE.sub("_", name).strip(" .")
    return (name or default)[:150]


class LocalStorage:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, key: str) -> Path:
        if not _KEY.fullmatch(key or "") or ".." in key:
            raise ValueError("invalid storage key")
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise ValueError("invalid storage key")
        return p

    @staticmethod
    def new_key(ext: str, area: str = "files") -> str:
        token = uuid.uuid4().hex
        return f"{area}/{token[:2]}/{token}.{ext}"

    def put(self, data: bytes, ext: str) -> str:
        key = self.new_key(ext)
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return key

    def put_stream(self, stream: BinaryIO, ext: str, limit: int) -> tuple[str, int]:
        """Copy a file-like object in 1 MB pieces; abort past `limit` bytes."""
        key = self.new_key(ext)
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        total = 0
        try:
            with open(p, "wb") as out:
                while True:
                    block = stream.read(CHUNK)
                    if not block:
                        break
                    total += len(block)
                    if total > limit:
                        raise ValueError("file too large")
                    out.write(block)
        except Exception:
            p.unlink(missing_ok=True)
            raise
        return key, total

    def adopt(self, temp_key: str, ext: str) -> str:
        """Move a finished temporary file into permanent storage (a rename, not a copy)."""
        key = self.new_key(ext)
        dst = self.path(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(self.path(temp_key), dst)
        return key

    def get(self, key: str) -> bytes:
        return self.path(key).read_bytes()

    def size(self, key: str) -> int:
        return self.path(key).stat().st_size

    def iter_bytes(self, key: str, chunk: int = CHUNK) -> Iterator[bytes]:
        with open(self.path(key), "rb") as f:
            while block := f.read(chunk):
                yield block

    def delete(self, key: str) -> None:
        try:
            p = self.path(key)
        except ValueError:
            return
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(8 * CHUNK):
            h.update(block)
    return h.hexdigest()


storage = LocalStorage(settings.file_storage_dir)
