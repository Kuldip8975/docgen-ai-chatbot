"""Whole-document understanding for long files.

RAG retrieves a few passages, which is right for specific questions but wrong for
"what is in this report?" or "make a deck from this 48-page report". Here the full
text is read (streamed, page-tagged) and summarised once into structured notes that
keep page references; the notes are cached on the file and reused for answers and
for document/deck generation.

Primary path: one call to a long-context model (Gemini, 1M tokens).
Fallback: map-reduce with the chat LLM over evenly spaced sections.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import List

from app.core.config import settings
from app.llm import LLMUnavailable, long_context_text, text as chat_text
from app.rag.stream_text import iter_text

logger = logging.getLogger(__name__)

NOTES_PROMPT = """You are an expert analyst. Read the whole document and write structured study notes in English
that let someone answer questions about it or build a presentation from it without reading it:

# <document title>
**Type & purpose:** one or two sentences (what kind of document, who wrote it, for whom, why).
**Overview:** 4-6 sentences covering the whole document.
## Structure
For every chapter/section in order: "### <section title> (pages X-Y)" followed by 2-5 bullets with the key points,
methods, features, numbers and conclusions of that section.
## Key facts and figures
Bullets with names, dates, technologies, metrics, results (with page numbers like [p.12]).
## Conclusions and future work

Rules: use only what the document says; keep proper nouns exact; cite pages as [p.N] using the [Page N] markers;
be thorough but concise (about 700-1200 words)."""

SECTION_PROMPT = """Summarise this part of a longer document in 5-10 precise bullets (keep names, numbers, page refs [p.N])."""


def full_text(path: Path, ext: str) -> str:
    if ext in ("pdf", "docx", "pptx", "txt", "md"):
        parts: List[str] = []
        size = 0
        for piece, _ in iter_text(path, ext):
            parts.append(piece)
            size += len(piece)
            if size > settings.max_summary_input_chars:
                parts.append("\n[… document truncated for summarisation …]")
                break
        return "".join(parts)
    from app.documents.analyzer import extract_text

    return extract_text(path.read_bytes(), ext)[: settings.max_summary_input_chars]


def _map_reduce(text: str, filename: str) -> str:
    section = 9000
    chunks = [text[i:i + section] for i in range(0, len(text), section)]
    if len(chunks) > 14:  # bounded cost: evenly spaced sections across the whole document
        step = len(chunks) / 14
        chunks = [chunks[int(i * step)] for i in range(14)]
    notes = [chat_text(SECTION_PROMPT, c, fast=True, max_tokens=700) for c in chunks]
    return chat_text(NOTES_PROMPT, f"Document: {filename}\n\nSection notes in order:\n\n" + "\n\n".join(notes), max_tokens=2500)


def summarize_document(path: Path, ext: str, filename: str) -> dict:
    text = full_text(path, ext)
    if not text.strip():
        raise LLMUnavailable("The document has no extractable text (it may be scanned images).")
    try:
        notes = long_context_text(NOTES_PROMPT, f"Document file: {filename}\n\n{text}", max_tokens=4000)
        engine = settings.long_context_model
    except LLMUnavailable as exc:
        logger.warning("Long-context summary failed (%s); using map-reduce", exc)
        notes = _map_reduce(text, filename)
        engine = "map-reduce:" + settings.llm_fast_model
    return {"notes": notes, "engine": engine, "input_chars": len(text)}
