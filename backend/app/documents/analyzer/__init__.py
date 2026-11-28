"""Template analysis entry points: full analysis (stored, shown in the UI) and a
compact outline (sent to the LLM, which has a small token budget)."""
from __future__ import annotations

import csv
import io
from typing import Any, Dict, List

from app.documents.analyzer.docx_analyzer import analyze_docx
from app.documents.analyzer.pptx_analyzer import analyze_pptx
from app.documents.analyzer.xlsx_analyzer import analyze_xlsx, column_letter
from app.documents.common import DocumentError, check_ooxml_package, short

__all__ = ["analyze", "outline_for_llm", "extract_text", "layout_summary"]


def analyze(data: bytes, ext: str) -> Dict[str, Any]:
    if ext in ("docx", "pptx", "xlsx"):
        check_ooxml_package(data)
    try:
        if ext == "docx":
            return analyze_docx(data)
        if ext == "pptx":
            return analyze_pptx(data)
        if ext == "xlsx":
            return analyze_xlsx(data)
        if ext == "pdf":
            from app.documents.analyzer.pdf_analyzer import analyze_pdf

            return analyze_pdf(data if not isinstance(data, (bytes, bytearray)) else __import__("io").BytesIO(data))
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError(f"Could not analyze the {ext.upper()} file ({type(exc).__name__}).") from exc
    return {"file_type": ext, "summary": {}}


_STOP = set("""the a an and or of to in on for with by at from as is are be this that these those it its into your our you
please make change update add remove delete edit set new old all any can should would will slide slides page pages document
deck sheet file text point points bullet bullets section""".split())


def _units(analysis: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Outline split into addressable units (a block, a slide, a sheet) with search keys."""
    ft = analysis.get("file_type")
    units: List[Dict[str, Any]] = []
    if ft == "docx":
        for hf in analysis.get("headers_footers", []):
            if hf["text"]:
                units.append({"lines": [f"[{hf['kind']} s{hf['section']}] {hf['text']}"], "key": hf["text"], "always": True})
        for b in analysis["blocks"]:
            if b["type"] == "paragraph":
                if not b["text"] and not b["images"]:
                    continue
                img = " [image]" if b["images"] else ""
                lst = " (list)" if b["is_list"] else ""
                heading = b["style"].lower().startswith(("heading", "title"))
                units.append({"id": b["id"], "lines": [f"{b['id']} <{b['style']}{lst}>{img} {short(b['text'], 180)}"],
                              "key": b["text"], "heading": heading})
            else:
                lines = [f"{b['id']} <table {b['rows']}x{b['cols']}>"]
                for r_i, row in enumerate(b["preview"][:8]):
                    lines.append(f"   r{r_i}: " + " | ".join(f"c{c_i}={v}" for c_i, v in enumerate(row)))
                units.append({"id": b["id"], "lines": lines, "key": " ".join(" ".join(r) for r in b["preview"])})
    elif ft == "pptx":
        layouts = [l["name"] for m in analysis["masters"] for l in m["layouts"]]
        units.append({"lines": ["Available layouts: " + ", ".join(layouts)], "key": "", "always": True})
        for s in analysis["slides"]:
            lines = [f"Slide {s['number']} (layout: {s['layout']})"]
            for sh in s["shapes"]:
                if "paragraphs" in sh:
                    text = " / ".join((f"[L{p['level']}] " if p["level"] else "") + p["text"] for p in sh["paragraphs"])
                    lines.append(f"   {sh['id']} <{sh['kind']}> {short(text, 220)}")
                elif "table" in sh:
                    lines.append(f"   {sh['id']} <table {sh['table']['rows']}x{sh['table']['cols']}>")
                    for r_i, row in enumerate(sh["table"]["preview"]):
                        lines.append(f"      row {r_i}: " + " | ".join(f"col {c_i}={v}" for c_i, v in enumerate(row)))
                elif sh["kind"] == "picture":
                    lines.append(f"   {sh['id']} <picture {sh['name']}>")
            units.append({"slide": s["number"], "lines": lines, "key": " ".join(lines), "heading": True,
                          "toc": f"Slide {s['number']}: {s['title']}"})
    elif ft == "xlsx":
        for s in analysis["sheets"]:
            lines = [f"Sheet '{s['name']}' range {s['dimensions']} header_row={s['header_row']} formulas={s['formula_count']}"]
            for r_i, row in enumerate(s["preview"][:12], start=1):
                if any(row):
                    lines.append(f"   row {r_i}: " + " | ".join(f"{column_letter(c_i)}{r_i}={v}" for c_i, v in enumerate(row, start=1) if v != ""))
            units.append({"lines": lines, "key": " ".join(lines), "always": True})
    return units


def outline_for_llm(analysis: Dict[str, Any], max_chars: int = 6000, focus: str | None = None) -> str:
    """Element-addressable outline of the document for edit planning.

    Small documents are sent whole. For long documents (hundreds of pages or slides)
    the outline is focused on the request: elements that match its words or explicit
    references ("slide 45", "p120", "t3") plus their neighbours, with all headings kept
    as a table of contents, so any part of a large document can be edited precisely."""
    import re

    units = _units(analysis)
    size = lambda u: sum(len(l) + 1 for l in u["lines"])
    if sum(size(u) for u in units) <= max_chars:
        return "\n".join(l for u in units for l in u["lines"])

    focus = (focus or "").lower()
    words = {w for w in re.findall(r"[a-z0-9][a-z0-9%.-]{2,}", focus) if w not in _STOP}
    slide_refs = {int(n) for n in re.findall(r"slide\s*#?\s*(\d+)", focus)}
    id_refs = set(re.findall(r"\b([pt]\d+)\b", focus))
    scores = []
    for i, u in enumerate(units):
        key = (u.get("key") or "").lower()
        score = sum(1 for w in words if w in key)
        if u.get("slide") in slide_refs or u.get("id") in id_refs:
            score += 20
        scores.append(score)

    chosen = {i for i, u in enumerate(units) if u.get("always")}
    budget = max_chars - sum(size(units[i]) for i in chosen)
    # table of contents: every heading, compactly (capped to a quarter of the budget)
    toc_lines, toc_budget = [], max_chars // 4
    for u in units:
        if u.get("heading"):
            line = u.get("toc") or u["lines"][0]
            if toc_budget - len(line) < 0:
                break
            toc_lines.append(line)
            toc_budget -= len(line) + 1
    budget -= sum(len(l) + 1 for l in toc_lines)

    ranked = sorted((i for i, sc in enumerate(scores) if sc > 0), key=lambda i: -scores[i])
    if not ranked:  # vague request: show the beginning
        ranked = list(range(len(units)))
    for i in ranked:
        span = range(max(0, i - 2), min(len(units), i + 7 if units[i].get("heading") else i + 3))
        for j in ([i] + [k for k in span if k != i]):
            if j in chosen:
                continue
            if size(units[j]) > budget:
                break
            chosen.add(j)
            budget -= size(units[j])
        if budget <= 200:
            break

    out = ["Document outline is long; showing the parts relevant to the request. Contents:"] + ["  " + t for t in toc_lines] + [""]
    gap = 0
    for i, u in enumerate(units):
        if i in chosen:
            if gap:
                out.append(f"   … {gap} element(s) omitted …")
                gap = 0
            out.extend(u["lines"])
        else:
            gap += 1
    if gap:
        out.append(f"   … {gap} element(s) omitted …")
    return "\n".join(out)


def layout_summary(analysis: Dict[str, Any]) -> str:
    """Short human/LLM readable description of the design (for answers about the template)."""
    ft = analysis.get("file_type")
    s = analysis.get("summary", {})
    if ft == "docx":
        ps = analysis["page_setup"][0] if analysis.get("page_setup") else {}
        m = ps.get("margins_cm", {})
        theme = analysis.get("theme", {})
        return (
            f"Word document: {s.get('paragraphs')} paragraphs, {s.get('tables')} tables, {s.get('images')} images, "
            f"{s.get('sections')} section(s). Page {ps.get('page_width_cm')}x{ps.get('page_height_cm')} cm {ps.get('orientation')}, "
            f"margins T{m.get('top')} B{m.get('bottom')} L{m.get('left')} R{m.get('right')} cm. "
            f"Header: {'yes' if s.get('has_header') else 'no'}, footer: {'yes' if s.get('has_footer') else 'no'}, logo: {'yes' if s.get('has_logo') else 'no'}. "
            f"Fonts: {', '.join(analysis.get('fonts_used', {}).keys()) or theme.get('body_font')}. "
            f"Colors: {', '.join(list(analysis.get('colors_used', {}).keys())[:5])}. "
            f"Styles: {', '.join(list(analysis.get('styles', {}).keys())[:8])}."
        )
    if ft == "pptx":
        size = analysis["slide_size_cm"]
        theme = analysis.get("theme", {})
        return (
            f"PowerPoint deck: {s.get('slides')} slides, {s.get('masters')} master(s), {s.get('layouts')} layouts, "
            f"{s.get('pictures')} pictures, {s.get('tables')} tables. Slide size {size['width']}x{size['height']} cm. "
            f"Theme fonts: {theme.get('heading_font')} / {theme.get('body_font')}. "
            f"Theme colors: {', '.join(v for v in list(theme.get('colors', {}).values())[:6] if v)}."
        )
    if ft == "pdf":
        return (f"PDF: {s.get('pages')} pages, {s.get('paper')}, {s.get('images')} images, "
                f"fonts: {', '.join(list(analysis.get('fonts_used', {}))[:6])}"
                + (f", {s.get('bookmarks')} bookmarks" if s.get("bookmarks") else "") + ".")
    if ft == "xlsx":
        parts = [f"{sh['name']} ({sh['dimensions']}, header row {sh['header_row']}, {sh['formula_count']} formulas, "
                 f"{len(sh['merged_cells'])} merged ranges, {len(sh['conditional_formatting'])} conditional formats)"
                 for sh in analysis["sheets"]]
        return f"Excel workbook with {s.get('sheets')} sheet(s): " + "; ".join(parts)
    return ""


def extract_text(data: bytes, ext: str) -> str:
    """Plain text for RAG indexing."""
    if ext in ("txt", "md"):
        return data.decode("utf-8", errors="replace")
    if ext == "csv":
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace"))))
        return "\n".join(" | ".join(r) for r in rows[:2000])
    if ext == "pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join((p.extract_text() or "") for p in reader.pages)
    if ext == "docx":
        from docx import Document

        doc = Document(io.BytesIO(data))
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for t in doc.tables:
            for r in t.rows:
                parts.append(" | ".join(c.text for c in r.cells))
        return "\n".join(parts)
    if ext == "pptx":
        from pptx import Presentation

        prs = Presentation(io.BytesIO(data))
        parts = []
        for i, slide in enumerate(prs.slides, start=1):
            parts.append(f"# Slide {i}")
            for sh in slide.shapes:
                if sh.has_text_frame and sh.text_frame.text.strip():
                    parts.append(sh.text_frame.text)
                if getattr(sh, "has_table", False) and sh.has_table:
                    for r in sh.table.rows:
                        parts.append(" | ".join(c.text for c in r.cells))
        return "\n".join(parts)
    if ext == "xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        parts = []
        for ws in wb.worksheets:
            parts.append(f"# Sheet {ws.title}")
            for row in ws.iter_rows(max_row=2000, values_only=True):
                if any(v is not None for v in row):
                    parts.append(" | ".join("" if v is None else str(v) for v in row))
        return "\n".join(parts)
    raise DocumentError(f"Unsupported file type: {ext}")
