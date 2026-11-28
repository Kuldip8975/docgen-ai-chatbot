"""Generate a new deck inside an existing template's design.

Each template slide is classified (title, section, content, table, closing). Every
new slide is a duplicate of the matching prototype slide, so per-slide logos,
background art, footers and exact text formatting are kept; only the title and
body text (and table cells) are replaced. Large content pictures are dropped from
copies while small ones (logos, icons) stay. If the template has no prototype for
a kind of slide, the template's own slide layout is used instead. Finally the
original template slides are removed.

Slide spec: {"kind": "title"|"section"|"content"|"table"|"closing",
             "title": str, "subtitle": str?, "bullets": [str | {"text","level"}],
             "table": [[str]]?, "notes": str?}
"""
from __future__ import annotations

import copy
from io import BytesIO
from typing import Any, Dict, List, Optional

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn
from pptx.util import Emu

from app.documents.common import DocumentError
from app.documents.editor.pptx_tools import (
    body_shape,
    delete_slide,
    duplicate_slide,
    set_shape_paragraphs,
    title_shape,
)

CLOSING_WORDS = ("thank", "question", "summary", "takeaway", "conclusion", "next step", "contact")


def _has_table(slide) -> bool:
    return any(getattr(s, "has_table", False) and s.has_table for s in slide.shapes)


def classify(prs) -> Dict[str, Any]:
    slides = list(prs.slides)
    protos: Dict[str, Any] = {}
    for i, slide in enumerate(slides):
        layout = slide.slide_layout.name.lower()
        title = title_shape(slide)
        title_text = title.text_frame.text.lower() if title is not None else ""
        if _has_table(slide):
            protos.setdefault("table", slide)
        elif i == len(slides) - 1 and i > 0 and any(w in title_text for w in CLOSING_WORDS):
            protos.setdefault("closing", slide)
        elif "title slide" in layout or (i == 0 and "title" in layout and "content" not in layout):
            protos.setdefault("title", slide)
        elif "section" in layout:
            protos.setdefault("section", slide)
        else:
            body = body_shape(slide, exclude=title)
            if body is not None:
                protos.setdefault("content", slide)
    if "title" not in protos and slides:
        protos["title"] = slides[0]
    return protos


def _layout(prs, *names: str):
    layouts = [l for m in prs.slide_masters for l in m.slide_layouts]
    for wanted in names:
        for l in layouts:
            if wanted in l.name.lower():
                return l
    return layouts[min(1, len(layouts) - 1)]


def _prune_copy(prs, slide, keep: List) -> None:
    """Remove big content pictures and clear leftover body text in a duplicated slide."""
    area = prs.slide_width * prs.slide_height
    for shape in list(slide.shapes):
        if shape in keep:
            continue
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE and (shape.width or 0) * (shape.height or 0) > 0.15 * area:
            shape._element.getparent().remove(shape._element)
        elif shape.has_text_frame and (shape.width or 0) * (shape.height or 0) > 0.08 * area:
            # a second large text area with old content (e.g. second column): empty it
            if shape.text_frame.text.strip():
                set_shape_paragraphs(shape, [""])


def fit_text(shape, prs, min_pt: float = 11.0) -> None:
    """Keep text inside its box: turn on word wrap and, when the text is long for the box,
    set a smaller explicit font size (estimated from box area and character count)."""
    from pptx.util import Pt

    tf = shape.text_frame
    tf.word_wrap = True
    # never let a text box run past the slide edge (bad templates happen)
    margin = int(prs.slide_width * 0.03)
    if shape.left is not None and shape.width is not None and shape.left + shape.width > prs.slide_width - margin:
        shape.width = max(int(prs.slide_width * 0.3), prs.slide_width - margin - shape.left)
    width_in = (shape.width or prs.slide_width) / 914400
    height_in = (shape.height or prs.slide_height) / 914400
    paragraphs = [p for p in tf.paragraphs if "".join(r.text for r in p.runs).strip()]
    if not paragraphs:
        return
    current = next((r.font.size.pt for p in paragraphs for r in p.runs if r.font.size), None) or 18.0
    size = current
    while size > min_pt:
        chars_per_line = max(1.0, width_in * 72 / (size * 0.5))        # ~0.5 em average glyph width
        lines = sum(max(1, -(-len("".join(r.text for r in p.runs)) // int(chars_per_line))) for p in paragraphs)
        needed_in = lines * size * 1.35 / 72                               # line height incl. spacing
        if needed_in <= height_in * 0.95:
            break
        size -= 1
    if size < current:
        for p in paragraphs:
            for r in p.runs:
                r.font.size = Pt(size)


def fill_table(shape, rows: List[List[str]]) -> None:
    from types import SimpleNamespace

    tbl_el = shape._element.graphic.graphicData.tbl
    trs = tbl_el.findall(qn("a:tr"))
    ncols = max(len(r) for r in rows)
    header_proto, data_proto = trs[0], trs[1] if len(trs) > 1 else trs[0]
    banded_proto = trs[2] if len(trs) > 2 else data_proto

    grid = tbl_el.find(qn("a:tblGrid"))
    cols = grid.findall(qn("a:gridCol"))
    total = sum(int(c.get("w")) for c in cols)
    for c in cols:
        grid.remove(c)
    for _ in range(ncols):
        grid.append(grid.makeelement(qn("a:gridCol"), {"w": str(int(total / ncols))}))
    for tr in trs:
        tbl_el.remove(tr)

    def build(proto, values):
        tr = copy.deepcopy(proto)
        tcs = tr.findall(qn("a:tc"))
        while len(tcs) < ncols:
            clone = copy.deepcopy(tcs[-1])
            tcs[-1].addnext(clone)
            tcs.append(clone)
        for extra in tcs[ncols:]:
            tr.remove(extra)
        for i, tc in enumerate(tr.findall(qn("a:tc"))):
            for attr in ("gridSpan", "hMerge", "rowSpan", "vMerge"):
                tc.attrib.pop(attr, None)
            from pptx.table import _Cell

            cell = _Cell(tc, None)
            set_shape_paragraphs(SimpleNamespace(text_frame=cell.text_frame), [str(values[i]) if i < len(values) else ""])
        return tr

    tbl_el.append(build(header_proto, rows[0]))
    for i, values in enumerate(rows[1:]):
        tbl_el.append(build(data_proto if i % 2 == 0 else banded_proto, values))
    row_h = int(data_proto.get("h", 370840))
    shape.height = Emu(row_h * len(rows))


def _add_table_shape(slide, body, rows: List[List[str]]):
    ncols = max(len(r) for r in rows)
    left, top, width = (body.left, body.top, body.width) if body is not None else (Emu(457200), Emu(1600200), Emu(8229600))
    gf = slide.shapes.add_table(len(rows), ncols, left, top, width, Emu(370840 * len(rows)))
    for r_i, r in enumerate(rows):
        for c_i in range(ncols):
            gf.table.cell(r_i, c_i).text = str(r[c_i]) if c_i < len(r) else ""
    if body is not None:
        body._element.getparent().remove(body._element)
    return gf


def place_picture(prs, slide, body, png: bytes, caption: Optional[str], text_beside: bool) -> List:
    """Put a figure in the body area: right half next to the bullets, or the whole area when
    the slide has no text. Aspect ratio is kept; a small caption goes under the picture."""
    from PIL import Image
    from pptx.util import Pt

    left = body.left if body is not None else int(prs.slide_width * 0.06)
    top = body.top if body is not None else int(prs.slide_height * 0.24)
    width = body.width if body is not None else int(prs.slide_width * 0.88)
    height = body.height if body is not None else int(prs.slide_height * 0.66)
    height = min(height, prs.slide_height - top - int(prs.slide_height * 0.06))
    if text_beside and body is not None:
        body.width = int(width * 0.48)
        left, width = left + int(width * 0.52), int(width * 0.48)
    cap_h = int(prs.slide_height * 0.06) if caption else 0
    w_px, h_px = Image.open(BytesIO(png)).size
    scale = min(width / w_px, (height - cap_h) / h_px)
    pw, ph = int(w_px * scale), int(h_px * scale)
    px, py = left + (width - pw) // 2, top + (height - cap_h - ph) // 2
    pic = slide.shapes.add_picture(BytesIO(png), Emu(px), Emu(py), Emu(pw), Emu(ph))
    pic.name = "Figure"
    pic.line.color.rgb = RGBColor(0xD1, 0xD5, 0xDB)
    pic.line.width = Pt(0.75)
    added = [pic]
    if caption:
        tb = slide.shapes.add_textbox(Emu(left), Emu(py + ph + int(cap_h * 0.15)), Emu(width), Emu(cap_h))
        tb.text_frame.word_wrap = True
        p = tb.text_frame.paragraphs[0]
        p.text = caption
        p.alignment = 2  # centre
        for r in p.runs:
            r.font.size = Pt(11)
            r.font.italic = True
            r.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)
        added.append(tb)
    return added


def generate_pptx(template: bytes, slides_spec: List[Dict[str, Any]], figures: Optional[Dict[str, Dict[str, Any]]] = None) -> bytes:
    if not slides_spec:
        raise DocumentError("There are no slides to generate.")
    prs = Presentation(BytesIO(template))
    original = list(prs.slides)
    protos = classify(prs)

    for spec in slides_spec:
        kind = spec.get("kind") or ("table" if spec.get("table") else "content")
        if kind in ("section", "title", "closing") and len(spec.get("bullets") or []) > 1:
            kind = "content"  # several points need a body area, not a one-line subtitle
        proto = protos.get(kind)
        if proto is None and kind == "closing":
            proto = protos.get("section") or protos.get("title")
        if proto is None and kind == "section":
            proto = protos.get("title")
        if proto is None and kind == "table":
            proto = protos.get("content")
        if proto is None and kind in ("content", "table"):
            proto = None

        if proto is not None:
            new = duplicate_slide(prs, proto)
        else:
            layout = _layout(prs, "title slide") if kind == "title" else _layout(prs, "title and content", "content", "title only")
            new = prs.slides.add_slide(layout)

        title = title_shape(new)
        if title is not None:
            set_shape_paragraphs(title, [str(spec.get("title", ""))])
        body = body_shape(new, exclude=title)
        keep = [s for s in (title, body) if s is not None]

        if kind == "table" and spec.get("table"):
            rows = [[str(c) for c in r] for r in spec["table"] if r]
            table_shape = next((s for s in new.shapes if getattr(s, "has_table", False) and s.has_table), None)
            if table_shape is not None:
                fill_table(table_shape, rows)
                keep.append(table_shape)
                if body is not None and spec.get("bullets"):
                    set_shape_paragraphs(body, spec["bullets"])
                elif body is not None and body is not table_shape:
                    set_shape_paragraphs(body, [""])
            else:
                keep.append(_add_table_shape(new, body, rows))
        elif body is not None:
            lines = spec.get("bullets") or ([spec["subtitle"]] if spec.get("subtitle") else [""])
            set_shape_paragraphs(body, lines)
        figure = (figures or {}).get(str(spec.get("image") or "").strip().upper()) if kind not in ("title", "closing", "table") else None
        if figure is not None:
            has_text = any((b.get("text") if isinstance(b, dict) else str(b)).strip() for b in spec.get("bullets") or [])
            if body is not None and not has_text:
                body._element.getparent().remove(body._element)
                keep += place_picture(prs, new, body, figure["png"], figure.get("caption"), text_beside=False)
                keep.remove(body)
                body = None
            else:
                keep += place_picture(prs, new, body, figure["png"], figure.get("caption"), text_beside=True)
        if body is not None and kind != "table":
            fit_text(body, prs)
        _prune_copy(prs, new, keep)
        if spec.get("notes"):
            new.notes_slide.notes_text_frame.text = str(spec["notes"])

    for slide in original:
        delete_slide(prs, slide)

    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue()


def blank_pptx_template() -> bytes:
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[0])
    s.shapes.title.text = "Title"
    s.placeholders[1].text = "Subtitle"
    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "Content"
    s.placeholders[1].text = "Point"
    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue()
