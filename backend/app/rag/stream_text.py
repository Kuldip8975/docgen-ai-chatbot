"""Stream text out of documents piece by piece with a progress fraction, so a
multi-GB text file or a 5,000-page PDF never has to be held in memory at once."""
from __future__ import annotations

import codecs
from pathlib import Path
from typing import Iterator, Tuple

Piece = Tuple[str, float]  # (text, fraction of the file processed)


def _plain(path: Path, block: int = 1024 * 1024) -> Iterator[Piece]:
    size = max(path.stat().st_size, 1)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    done = 0
    with open(path, "rb") as f:
        while data := f.read(block):
            done += len(data)
            yield decoder.decode(data), done / size
        tail = decoder.decode(b"", final=True)
        if tail:
            yield tail, 1.0


def _pdf(path: Path) -> Iterator[Piece]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    n = max(len(reader.pages), 1)
    for i, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:  # one broken page must not stop the file
            text = ""
        if text.strip():
            yield f"\n\n[Page {i}]\n{text}", i / n


def _docx(path: Path) -> Iterator[Piece]:
    from docx import Document
    from docx.oxml.ns import qn

    doc = Document(str(path))
    body = list(doc.element.body.iterchildren())
    n = max(len(body), 1)
    buf = []
    for i, el in enumerate(body, start=1):
        if el.tag == qn("w:p"):
            text = "".join(t.text or "" for t in el.iter(qn("w:t")))
            if text.strip():
                buf.append(text)
        elif el.tag == qn("w:tbl"):
            for tr in el.iter(qn("w:tr")):
                cells = ["".join(t.text or "" for t in tc.iter(qn("w:t"))) for tc in tr.iter(qn("w:tc"))]
                buf.append(" | ".join(cells))
        if len(buf) >= 200:
            yield "\n".join(buf) + "\n", i / n
            buf = []
    if buf:
        yield "\n".join(buf), 1.0


def _pptx(path: Path) -> Iterator[Piece]:
    from pptx import Presentation

    prs = Presentation(str(path))
    slides = list(prs.slides)
    n = max(len(slides), 1)
    for i, slide in enumerate(slides, start=1):
        parts = [f"\n\n[Slide {i}]"]
        for sh in slide.shapes:
            if sh.has_text_frame and sh.text_frame.text.strip():
                parts.append(sh.text_frame.text)
            if getattr(sh, "has_table", False) and sh.has_table:
                parts += [" | ".join(c.text for c in r.cells) for r in sh.table.rows]
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            parts.append("Notes: " + slide.notes_slide.notes_text_frame.text)
        yield "\n".join(parts), i / n


def iter_text(path: Path, ext: str) -> Iterator[Piece]:
    if ext in ("txt", "md"):
        return _plain(path)
    if ext == "pdf":
        return _pdf(path)
    if ext == "docx":
        return _docx(path)
    if ext == "pptx":
        return _pptx(path)
    return iter(())


def iter_chunks(pieces: Iterator[Piece], chunk_size: int, overlap: int) -> Iterator[Tuple[str, float]]:
    """Incrementally split streamed text into overlapping chunks (same splitter as LangChain RAG)."""
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    splitter = RecursiveCharacterTextSplitter(chunk_size=chunk_size, chunk_overlap=overlap)
    buffer = ""
    fraction = 0.0
    for text, fraction in pieces:
        buffer += text
        if len(buffer) < chunk_size * 8:
            continue
        parts = splitter.split_text(buffer)
        # keep the last part: it may continue in the next piece
        for part in parts[:-1]:
            if part.strip():
                yield part, fraction
        buffer = parts[-1] if parts else ""
    if buffer.strip():
        for part in splitter.split_text(buffer):
            if part.strip():
                yield part, 1.0
