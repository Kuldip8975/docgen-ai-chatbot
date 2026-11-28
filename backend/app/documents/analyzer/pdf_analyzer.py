"""Layout facts for PDFs: page count and sizes, fonts, images, bookmarks, metadata.
(PDFs are fixed-layout output; they are read for content, not edited in place.)"""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List

from pypdf import PdfReader

MM = 72 / 25.4
NAMED = {(210, 297): "A4", (297, 420): "A3", (216, 279): "Letter", (216, 356): "Legal"}


def _paper(w: int, h: int) -> str:
    key = (min(w, h), max(w, h))
    name = next((n for (a, b), n in NAMED.items() if abs(a - key[0]) <= 2 and abs(b - key[1]) <= 2), f"{w}×{h} mm")
    return f"{name} {'landscape' if w > h else 'portrait'}"


def analyze_pdf(path) -> Dict[str, Any]:
    reader = PdfReader(path if hasattr(path, 'read') else str(path))
    sizes: Counter = Counter()
    fonts: Counter = Counter()
    images = 0
    for page in reader.pages[:300]:
        w, h = round(float(page.mediabox.width) / MM), round(float(page.mediabox.height) / MM)
        sizes[_paper(w, h)] += 1
        res = page.get("/Resources") or {}
        for f in (res.get("/Font") or {}).values():
            try:
                name = str(f.get_object().get("/BaseFont", "")).lstrip("/")
                fonts[name.split("+", 1)[-1]] += 1
            except Exception:
                pass
        try:
            images += len(page.images)
        except Exception:
            pass

    outline: List[str] = []

    def walk(items, depth=0):
        for it in items:
            if isinstance(it, list):
                walk(it, depth + 1)
            elif len(outline) < 80:
                try:
                    outline.append(("  " * depth) + str(it.title))
                except Exception:
                    pass

    try:
        walk(reader.outline)
    except Exception:
        pass
    meta = reader.metadata or {}
    return {
        "file_type": "pdf",
        "summary": {"pages": len(reader.pages), "paper": sizes.most_common(1)[0][0] if sizes else None,
                    "images": images, "fonts": len(fonts), "bookmarks": len(outline)},
        "paper_sizes": dict(sizes),
        "fonts_used": dict(fonts.most_common(12)),
        "outline": outline,
        "metadata": {k.lstrip("/"): str(v)[:200] for k, v in meta.items()},
    }
