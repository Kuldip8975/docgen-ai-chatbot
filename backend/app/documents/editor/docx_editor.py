"""Apply edit operations to a Word document without touching its layout.

All targets are resolved to XML elements *before* any operation runs, so ids
(p3, t0, t0.r2.c1, header0, footer0) always refer to the original document even
when earlier operations insert or delete content. New paragraphs and table rows
are deep copies of existing ones, so they inherit the exact formatting.

Operations:
  {"op": "replace_text", "find": str, "replace": str, "match_case": bool?}
  {"op": "set_text", "target": "p3" | "t0.r1.c2" | "header0" | "footer0", "text": str}
  {"op": "insert_after", "target": "p3" | "t0", "texts": [str], "like": "p5"?}
  {"op": "delete", "target": "p3" | "t0" | "t0.r2"}
  {"op": "add_table_row", "target": "t0", "values": [str], "like_row": int?}
"""
from __future__ import annotations

import copy
import re
from io import BytesIO
from typing import Any, Dict, Iterator, List, Tuple

from docx import Document
from docx.oxml.ns import qn
from docx.table import _Cell
from docx.text.paragraph import Paragraph

from app.documents.common import DocumentError
from app.documents.editor.text_runs import replace_in_runs

DRAWING_TAGS = (qn("w:drawing"), qn("w:pict"), qn("w:object"))


def _has_drawing(element) -> bool:
    return any(True for tag in DRAWING_TAGS for _ in element.iter(tag))


def all_paragraphs(doc) -> Iterator[Paragraph]:
    """Every paragraph in body, tables, text boxes, headers and footers."""
    parts = [doc.element.body]
    for s in doc.sections:
        for hf in (s.header, s.footer, s.first_page_header, s.first_page_footer, s.even_page_header, s.even_page_footer):
            if not hf.is_linked_to_previous:
                parts.append(hf._element)
    seen = set()
    for root in parts:
        for p in root.iter(qn("w:p")):
            if id(p) in seen:
                continue
            seen.add(id(p))
            yield Paragraph(p, doc.part)


def set_paragraph_text(paragraph: Paragraph, text: str) -> None:
    """Replace a paragraph's text, keeping the formatting of its first text run
    and leaving images, fields and bookmarks alone."""
    runs = [r for r in paragraph.runs if not _has_drawing(r._r)]
    text_runs = [r for r in runs if r.text]
    keeper = text_runs[0] if text_runs else (runs[0] if runs else None)
    if keeper is None:
        paragraph.add_run(text)
        return
    keeper.text = text
    for r in runs:
        if r is not keeper and r.text:
            r._r.getparent().remove(r._r)
    # hyperlinks hold their own runs; clear their text so nothing old remains
    for h in paragraph._p.findall(qn("w:hyperlink")):
        for t in h.iter(qn("w:t")):
            if keeper._r not in h.iter(qn("w:r")):
                t.text = ""


def clone_paragraph_after(anchor_element, prototype: Paragraph, text: str):
    new_p = copy.deepcopy(prototype._p)
    # never duplicate logos/images that lived in the prototype paragraph
    for run in list(new_p.iter(qn("w:r"))):
        if _has_drawing(run):
            run.getparent().remove(run)
    for br in list(new_p.iter(qn("w:br"))):
        if br.get(qn("w:type")) == "page":
            br.getparent().remove(br)
    anchor_element.addnext(new_p)
    para = Paragraph(new_p, prototype._parent)
    set_paragraph_text(para, text)
    return new_p


def _set_cell_text(cell: _Cell, text: str) -> None:
    paragraphs = cell.paragraphs
    set_paragraph_text(paragraphs[0], text)
    for extra in paragraphs[1:]:
        if not _has_drawing(extra._p):
            extra._p.getparent().remove(extra._p)


class DocxEditor:
    def __init__(self, data: bytes):
        self.doc = Document(BytesIO(data))
        self.paragraphs = self.doc.paragraphs
        self.tables = self.doc.tables
        self.log: List[str] = []

    # ── target resolution ──────────────────────────────────────────────
    def _paragraph(self, target: str) -> Paragraph:
        m = re.fullmatch(r"p(\d+)", target or "")
        if not m or int(m.group(1)) >= len(self.paragraphs):
            raise DocumentError(f"Unknown paragraph '{target}'.")
        return self.paragraphs[int(m.group(1))]

    def _table(self, target: str):
        m = re.fullmatch(r"t(\d+)", target or "")
        if not m or int(m.group(1)) >= len(self.tables):
            raise DocumentError(f"Unknown table '{target}'.")
        return self.tables[int(m.group(1))]

    def _resolve(self, target: str) -> Tuple[str, Any]:
        target = (target or "").strip()
        if re.fullmatch(r"p\d+", target):
            return "paragraph", self._paragraph(target)
        if re.fullmatch(r"t\d+", target):
            return "table", self._table(target)
        m = re.fullmatch(r"(t\d+)\.r(\d+)(?:\.c(\d+))?", target)
        if m:
            table = self._table(m.group(1))
            r = int(m.group(2))
            if r >= len(table.rows):
                raise DocumentError(f"Table {m.group(1)} has no row {r}.")
            if m.group(3) is None:
                return "row", table.rows[r]
            c = int(m.group(3))
            cells = table.rows[r].cells
            if c >= len(cells):
                raise DocumentError(f"Row {r} of {m.group(1)} has no column {c}.")
            return "cell", cells[c]
        m = re.fullmatch(r"(header|footer)(\d*)", target)
        if m:
            idx = int(m.group(2) or 0)
            if idx >= len(self.doc.sections):
                raise DocumentError(f"There is no section {idx}.")
            s = self.doc.sections[idx]
            return m.group(1), s.header if m.group(1) == "header" else s.footer
        raise DocumentError(f"Unknown target '{target}'.")

    # ── apply ──────────────────────────────────────────────────────────
    def apply(self, operations: List[Dict[str, Any]]) -> bytes:
        resolved = []
        for i, op in enumerate(operations):
            name = op.get("op")
            if name == "replace_text":
                resolved.append((op, None, None))
                continue
            kind, obj = self._resolve(op.get("target", ""))
            like = None
            if name == "insert_after" and op.get("like"):
                like = self._paragraph(op["like"])
            if name == "add_table_row" and kind != "table":
                raise DocumentError(f"Operation {i + 1}: add_table_row needs a table target like 't0'.")
            resolved.append((op, (kind, obj), like))

        for op, target, like in resolved:
            getattr(self, f"_op_{op['op']}", self._unknown)(op, target, like)

        buf = BytesIO()
        self.doc.save(buf)
        return buf.getvalue()

    def _unknown(self, op, *_):
        raise DocumentError(f"Unknown operation '{op.get('op')}'.")

    def _op_replace_text(self, op, *_):
        find, repl = op.get("find", ""), op.get("replace", "")
        total = 0
        for p in all_paragraphs(self.doc):
            total += replace_in_runs(p.runs, find, repl, op.get("match_case", True))
        self.log.append(f"Replaced '{find}' → '{repl}' ({total} place{'s' if total != 1 else ''})")
        if total == 0:
            raise DocumentError(f"Text '{find}' was not found in the document.")

    def _op_set_text(self, op, target, _):
        kind, obj = target
        text = str(op.get("text", ""))
        if kind == "paragraph":
            set_paragraph_text(obj, text)
        elif kind == "cell":
            _set_cell_text(obj, text)
        elif kind in ("header", "footer"):
            paras = [p for p in obj.paragraphs if p.text.strip()] or obj.paragraphs
            set_paragraph_text(paras[0], text)
        else:
            raise DocumentError(f"set_text cannot target a {kind}.")
        self.log.append(f"Updated {op['target']}")

    def _op_insert_after(self, op, target, like):
        kind, obj = target
        texts = op.get("texts") or ([op["text"]] if op.get("text") else [])
        if not texts:
            raise DocumentError("insert_after needs 'texts'.")
        if kind == "paragraph":
            anchor = obj._p
            prototype = like or obj
        elif kind == "table":
            anchor = obj._tbl
            if like is None:
                raise DocumentError("Inserting after a table needs 'like': a paragraph id to copy formatting from.")
            prototype = like
        else:
            raise DocumentError(f"insert_after cannot target a {kind}.")
        for text in texts:
            anchor = clone_paragraph_after(anchor, prototype, str(text))
        self.log.append(f"Inserted {len(texts)} paragraph(s) after {op['target']}")

    def _op_delete(self, op, target, _):
        kind, obj = target
        if kind == "paragraph":
            el = obj._p
        elif kind == "table":
            el = obj._tbl
        elif kind == "row":
            el = obj._tr
        else:
            raise DocumentError(f"delete cannot target a {kind}.")
        el.getparent().remove(el)
        self.log.append(f"Deleted {op['target']}")

    def _op_add_table_row(self, op, target, _):
        _, table = target
        rows = table.rows
        if not rows:
            raise DocumentError("The table has no row to copy formatting from.")
        like = op.get("like_row")
        proto = rows[like] if isinstance(like, int) and 0 <= like < len(rows) else rows[-1]
        values = [str(v) for v in op.get("values", [])]
        new_tr = copy.deepcopy(proto._tr)
        rows[-1]._tr.addnext(new_tr)
        from docx.table import _Row

        new_row = _Row(new_tr, table)
        for i, cell in enumerate(new_row.cells):
            _set_cell_text(cell, values[i] if i < len(values) else "")
        self.log.append(f"Added a row to {op['target']}")


def apply_docx_operations(data: bytes, operations: List[Dict[str, Any]]) -> Tuple[bytes, List[str]]:
    editor = DocxEditor(data)
    out = editor.apply(operations)
    return out, editor.log
