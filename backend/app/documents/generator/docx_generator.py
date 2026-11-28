"""Generate new Word content inside an existing template's design.

The template keeps its page setup, margins, headers and footers (logos included),
styles, theme and numbering. Its body is replaced by new blocks, and every new
block is a deep copy of a *prototype* element found in the template (the first
Heading 1, the first body paragraph, the first bulleted item, the first table),
so direct formatting (fonts, colors, spacing, borders, shading) is reproduced
exactly, not just the named style.

Blocks: {"type": "title"|"heading"|"paragraph"|"bullet"|"numbered"|"table"|"page_break",
         "text": str, "level": 1-3, "rows": [[str]] (table, first row = header)}
"""
from __future__ import annotations

import copy
from io import BytesIO
from typing import Any, Dict, List, Optional

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.paragraph import Paragraph

from app.documents.common import DocumentError
from app.documents.editor.docx_editor import _has_drawing, set_paragraph_text


def _is_list(p: Paragraph) -> bool:
    pPr = p._p.pPr
    return (pPr is not None and pPr.numPr is not None) or "list" in p.style.name.lower()


def _max_font(p: Paragraph) -> float:
    sizes = [r.font.size.pt for r in p.runs if r.font.size]
    if sizes:
        return max(sizes)
    style = p.style
    while style is not None:
        if style.font.size:
            return style.font.size.pt
        style = style.base_style
    return 11.0


def _all_bold(p: Paragraph) -> bool:
    runs = [r for r in p.runs if r.text.strip()]
    return bool(runs) and all((r.bold if r.bold is not None else bool(p.style.font.bold)) for r in runs)


class Prototypes:
    def __init__(self, doc):
        self.doc = doc
        self.title: Optional[Paragraph] = None
        self.headings: Dict[int, Paragraph] = {}
        self.body: Optional[Paragraph] = None
        self.bullet: Optional[Paragraph] = None
        self.numbered: Optional[Paragraph] = None
        self.table = doc.tables[0]._tbl if doc.tables else None
        paragraphs = [p for p in doc.paragraphs if p.text.strip()]
        body_sizes = sorted(_max_font(p) for p in paragraphs if len(p.text) > 60) or [11.0]
        body_size = body_sizes[len(body_sizes) // 2]

        for p in paragraphs:
            name = p.style.name.lower()
            if name == "title" and self.title is None:
                self.title = p
            elif name.startswith("heading"):
                try:
                    level = int(name.split()[-1])
                except ValueError:
                    level = 1
                self.headings.setdefault(level, p)
            elif _is_list(p):
                numbered = self._is_numbered(p)
                if numbered and self.numbered is None:
                    self.numbered = p
                elif not numbered and self.bullet is None:
                    self.bullet = p
            elif self.body is None and len(p.text) > 40 and not _all_bold(p):
                self.body = p

        # templates that format headings by hand instead of with Heading styles
        if not self.headings:
            candidates = [p for p in paragraphs if len(p.text) < 90 and not _is_list(p)
                          and (_all_bold(p) or _max_font(p) > body_size + 1) and p is not self.title]
            ranked = sorted({_max_font(p) for p in candidates}, reverse=True)
            for p in candidates:
                level = ranked.index(_max_font(p)) + 1
                if level <= 3:
                    self.headings.setdefault(level, p)
        # a hand-formatted title: the biggest font among the first paragraphs
        if self.title is None:
            head = [p for p in paragraphs[:4] if not _is_list(p) and p not in self.headings.values()]
            biggest = max(head, key=_max_font, default=None)
            heading_size = max((_max_font(h) for h in self.headings.values()), default=body_size)
            if biggest is not None and _max_font(biggest) >= max(body_size + 4, heading_size + 2):
                self.title = biggest
        if self.title is None and self.headings:
            self.title = self.headings[min(self.headings)]

        # subtitle: the short line right after the title, if it is formatted differently
        self.subtitle: Optional[Paragraph] = None
        if self.title is not None and self.title in paragraphs:
            i = paragraphs.index(self.title)
            nxt = paragraphs[i + 1] if i + 1 < len(paragraphs) else None
            if nxt is not None and not _is_list(nxt) and nxt not in self.headings.values() and len(nxt.text) < 140:
                self.subtitle = nxt

        # body: a long, plain (not italic, not bold) paragraph, preferring the most typical one
        special = {id(x) for x in [self.title, self.subtitle, *self.headings.values()] if x is not None}
        plain = [p for p in paragraphs if id(p) not in special and not _is_list(p) and not _all_bold(p)]
        not_italic = [p for p in plain if not any(r.italic for r in p.runs if r.text.strip())]
        for pool in ([p for p in not_italic if len(p.text) > 80], [p for p in not_italic if len(p.text) > 30], not_italic, plain):
            if pool:
                self.body = pool[0]
                break

    def _is_numbered(self, p: Paragraph) -> bool:
        numPr = p._p.pPr.numPr if p._p.pPr is not None else None
        if numPr is None or numPr.numId is None:
            return "number" in p.style.name.lower()
        try:
            numbering = self.doc.part.numbering_part.element
            num_id = numPr.numId.val
            ilvl = numPr.ilvl.val if numPr.ilvl is not None else 0
            for num in numbering.findall(qn("w:num")):
                if num.get(qn("w:numId")) == str(num_id):
                    abs_id = num.find(qn("w:abstractNumId")).get(qn("w:val"))
                    for absn in numbering.findall(qn("w:abstractNum")):
                        if absn.get(qn("w:abstractNumId")) == abs_id:
                            for lvl in absn.findall(qn("w:lvl")):
                                if lvl.get(qn("w:ilvl")) == str(ilvl):
                                    fmt = lvl.find(qn("w:numFmt"))
                                    return fmt is not None and fmt.get(qn("w:val")) not in ("bullet", "none")
        except (NotImplementedError, AttributeError, KeyError):
            pass
        return False

    def heading(self, level: int) -> Optional[Paragraph]:
        if level in self.headings:
            return self.headings[level]
        if self.headings:
            nearest = min(self.headings, key=lambda l: abs(l - level))
            return self.headings[nearest]
        return None


def _style_exists(doc, name: str) -> bool:
    try:
        doc.styles[name]
        return True
    except KeyError:
        return False


def _append(body, el):
    sect = body.find(qn("w:sectPr"))
    if sect is not None:
        sect.addprevious(el)
    else:
        body.append(el)


def _new_paragraph(doc, proto: Optional[Paragraph], text: str, fallback_style: str, fallback_prefix: str = ""):
    body = doc.element.body
    if proto is not None:
        el = copy.deepcopy(proto._p)
        for run in list(el.iter(qn("w:r"))):
            if _has_drawing(run):
                run.getparent().remove(run)
        for br in list(el.iter(qn("w:br"))):
            if br.get(qn("w:type")) == "page":
                br.getparent().remove(br)
        _append(body, el)
        set_paragraph_text(Paragraph(el, doc.part), text)
        return
    style = fallback_style if _style_exists(doc, fallback_style) else None
    p = doc.add_paragraph(fallback_prefix + text, style=style)
    _append(body, p._p)


def _table_from_prototype(doc, proto_tbl, rows: List[List[str]]):
    ncols = max(len(r) for r in rows)
    tbl = copy.deepcopy(proto_tbl)
    trs = tbl.findall(qn("w:tr"))
    header_proto = trs[0]
    data_proto = trs[1] if len(trs) > 1 else trs[0]
    banded_proto = trs[2] if len(trs) > 2 else data_proto
    for tr in trs:
        tbl.remove(tr)

    grid = tbl.find(qn("w:tblGrid"))
    total = 0
    if grid is not None:
        cols = grid.findall(qn("w:gridCol"))
        total = sum(int(c.get(qn("w:w"), 0) or 0) for c in cols)
        for c in cols:
            grid.remove(c)
        width = int(total / ncols) if total else 0
        for _ in range(ncols):
            gc = grid.makeelement(qn("w:gridCol"), {qn("w:w"): str(width)})
            grid.append(gc)

    def build_row(proto_tr, values):
        tr = copy.deepcopy(proto_tr)
        tcs = tr.findall(qn("w:tc"))
        while len(tcs) < ncols:
            clone = copy.deepcopy(tcs[-1])
            tcs[-1].addnext(clone)
            tcs.append(clone)
        for extra in tcs[ncols:]:
            tr.remove(extra)
        for i, tc in enumerate(tr.findall(qn("w:tc"))):
            tcPr = tc.find(qn("w:tcPr"))
            if tcPr is not None:
                span = tcPr.find(qn("w:gridSpan"))
                if span is not None:
                    tcPr.remove(span)
                tcW = tcPr.find(qn("w:tcW"))
                if tcW is not None and total and tcW.get(qn("w:type")) in ("dxa", None):
                    tcW.set(qn("w:w"), str(int(total / ncols)))
            paras = tc.findall(qn("w:p"))
            for extra in paras[1:]:
                tc.remove(extra)
            set_paragraph_text(Paragraph(paras[0], doc.part), str(values[i]) if i < len(values) else "")
        return tr

    tbl.append(build_row(header_proto, rows[0]))
    for i, values in enumerate(rows[1:]):
        tbl.append(build_row(data_proto if i % 2 == 0 else banded_proto, values))
    _append(doc.element.body, tbl)


def generate_docx(template: bytes, blocks: List[Dict[str, Any]], keep_leading_images: bool = True) -> bytes:
    if not blocks:
        raise DocumentError("There is no content to write.")
    doc = Document(BytesIO(template))
    protos = Prototypes(doc)
    body = doc.element.body

    # remove the old body, keeping a leading logo/letterhead and the section settings
    keep = set()
    if keep_leading_images:
        for child in body.iterchildren():
            if child.tag == qn("w:p") and _has_drawing(child) and not "".join(t.text or "" for t in child.iter(qn("w:t"))).strip():
                keep.add(child)
            elif child.tag == qn("w:p") and not "".join(t.text or "" for t in child.iter(qn("w:t"))).strip():
                continue
            else:
                break
    for child in list(body.iterchildren()):
        if child.tag == qn("w:sectPr") or child in keep:
            continue
        body.remove(child)

    for b in blocks:
        kind = b.get("type", "paragraph")
        text = str(b.get("text", ""))
        if kind == "title":
            _new_paragraph(doc, protos.title, text, "Title")
        elif kind == "subtitle":
            _new_paragraph(doc, protos.subtitle or protos.body, text, "Subtitle")
        elif kind == "heading":
            level = int(b.get("level") or 1)
            _new_paragraph(doc, protos.heading(level), text, f"Heading {level}")
        elif kind == "bullet":
            _new_paragraph(doc, protos.bullet, text, "List Bullet", "• " if protos.bullet is None and not _style_exists(doc, "List Bullet") else "")
        elif kind == "numbered":
            _new_paragraph(doc, protos.numbered or protos.bullet, text, "List Number")
        elif kind == "table":
            rows = [[str(c) for c in r] for r in (b.get("rows") or []) if r]
            if not rows:
                continue
            if protos.table is not None:
                _table_from_prototype(doc, protos.table, rows)
            else:
                t = doc.add_table(rows=len(rows), cols=max(len(r) for r in rows))
                if _style_exists(doc, "Table Grid"):
                    t.style = doc.styles["Table Grid"]
                for r_i, r in enumerate(rows):
                    for c_i, v in enumerate(r):
                        t.cell(r_i, c_i).text = v
                        if r_i == 0:
                            for run in t.cell(r_i, c_i).paragraphs[0].runs:
                                run.bold = True
                _append(body, t._tbl)
            # a little space after the table, in body style
            _new_paragraph(doc, protos.body, "", "Normal")
        elif kind == "page_break":
            p = doc.add_paragraph()
            p.add_run().add_break(__import__("docx.enum.text", fromlist=["WD_BREAK"]).WD_BREAK.PAGE)
            _append(body, p._p)
        else:
            _new_paragraph(doc, protos.body, text, "Normal")

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def blank_docx_template() -> bytes:
    """A clean default template for requests that come without one."""
    doc = Document()
    for s in doc.sections:
        s.left_margin = s.right_margin = Pt(72)
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    doc.add_paragraph("Title", style="Title")
    doc.add_paragraph("Heading", style="Heading 1")
    doc.add_paragraph("Body text paragraph used as the formatting prototype for generated content.")
    doc.add_paragraph("Bullet", style="List Bullet")
    t = doc.add_table(rows=2, cols=2)
    t.style = doc.styles["Light Grid Accent 1"] if _style_exists(doc, "Light Grid Accent 1") else doc.styles["Table Grid"]
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()
