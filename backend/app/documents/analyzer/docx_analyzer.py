"""Deep structure analysis of a Word document.

Captures everything needed to reproduce or preserve the layout: page setup and
margins per section, headers/footers (text + images), styles with their fonts and
colors, theme colors/fonts, every body paragraph and table in order (with stable
ids p0.. / t0.. used by the editor), table borders and shading, and every image
with its size and position (inline or floating).
"""
from __future__ import annotations

from collections import Counter
from io import BytesIO
from typing import Any, Dict, List, Optional

from docx import Document
from docx.oxml.ns import qn
from lxml import etree

from app.documents.common import cm, color_hex, short

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
}


def _font_of_run(run) -> Dict[str, Any]:
    f = run.font
    return {
        "name": f.name,
        "size_pt": f.size.pt if f.size else None,
        "bold": f.bold,
        "italic": f.italic,
        "underline": bool(f.underline) if f.underline is not None else None,
        "color": color_hex(f.color),
        "highlight": str(f.highlight_color).split(".")[-1].split(" ")[0] if f.highlight_color else None,
    }


def _style_font(style) -> Dict[str, Any]:
    f = style.font
    return {
        "name": f.name,
        "size_pt": f.size.pt if f.size else None,
        "bold": f.bold,
        "italic": f.italic,
        "color": color_hex(f.color),
        "based_on": style.base_style.name if getattr(style, "base_style", None) is not None else None,
    }


def _images_in(element, location: str) -> List[Dict[str, Any]]:
    images = []
    for kind in ("inline", "anchor"):
        for node in element.iter(f"{{{NS['wp']}}}{kind}"):
            extent = node.find("wp:extent", NS)
            doc_pr = node.find("wp:docPr", NS)
            info: Dict[str, Any] = {
                "location": location,
                "placement": "inline" if kind == "inline" else "floating",
                "name": doc_pr.get("name") if doc_pr is not None else None,
                "description": doc_pr.get("descr") if doc_pr is not None else None,
                "width_cm": cm(extent.get("cx")) if extent is not None else None,
                "height_cm": cm(extent.get("cy")) if extent is not None else None,
            }
            if kind == "anchor":
                for axis in ("positionH", "positionV"):
                    pos = node.find(f"wp:{axis}", NS)
                    if pos is not None:
                        offset = pos.find("wp:posOffset", NS)
                        align = pos.find("wp:align", NS)
                        info[axis] = {
                            "relative_from": pos.get("relativeFrom"),
                            "offset_cm": cm(offset.text) if offset is not None else None,
                            "align": align.text if align is not None else None,
                        }
                info["behind_text"] = node.get("behindDoc") == "1"
                wrap = next((c.tag.split("}")[1] for c in node if c.tag.split("}")[1].startswith("wrap")), None)
                info["wrap"] = wrap
            images.append(info)
    return images


def _borders(tbl_element) -> Dict[str, Any]:
    tbl_pr = tbl_element.find(qn("w:tblPr"))
    out: Dict[str, Any] = {}
    if tbl_pr is None:
        return out
    borders = tbl_pr.find(qn("w:tblBorders"))
    if borders is not None:
        for b in borders:
            out[b.tag.split("}")[1]] = {
                "style": b.get(qn("w:val")),
                "size_eighth_pt": b.get(qn("w:sz")),
                "color": b.get(qn("w:color")),
            }
    return out


def _cell_shading(cell) -> Optional[str]:
    tc_pr = cell._tc.tcPr
    if tc_pr is None:
        return None
    shd = tc_pr.find(qn("w:shd"))
    return shd.get(qn("w:fill")) if shd is not None else None


def _theme(doc) -> Dict[str, Any]:
    for part in doc.part.package.iter_parts():
        if str(part.partname).endswith("/theme/theme1.xml"):
            root = etree.fromstring(part.blob)
            colors = {}
            scheme = root.find(".//a:clrScheme", NS)
            if scheme is not None:
                for c in scheme:
                    val = (c[0].get("lastClr") or c[0].get("val")) if len(c) else None
                    colors[c.tag.split("}")[1]] = f"#{val}" if val else None
            major = root.find(".//a:majorFont/a:latin", NS)
            minor = root.find(".//a:minorFont/a:latin", NS)
            return {
                "colors": colors,
                "heading_font": major.get("typeface") if major is not None else None,
                "body_font": minor.get("typeface") if minor is not None else None,
            }
    return {}


def _header_footer(hf, kind: str, section_index: int) -> Dict[str, Any]:
    text = " / ".join(p.text for p in hf.paragraphs if p.text.strip())
    for t in hf.tables:
        text += " / " + " | ".join(c.text for r in t.rows for c in r.cells if c.text.strip())
    return {
        "section": section_index,
        "kind": kind,
        "linked_to_previous": hf.is_linked_to_previous,
        "text": short(text, 300),
        "images": _images_in(hf._element, f"{kind}[{section_index}]"),
        "has_table": bool(hf.tables),
    }


def analyze_docx(data: bytes) -> Dict[str, Any]:
    doc = Document(BytesIO(data) if isinstance(data, (bytes, bytearray)) else str(data))

    sections = []
    headers_footers = []
    for i, s in enumerate(doc.sections):
        sections.append({
            "index": i,
            "page_width_cm": cm(s.page_width),
            "page_height_cm": cm(s.page_height),
            "orientation": str(s.orientation).split(".")[-1].split(" ")[0].lower(),
            "margins_cm": {
                "top": cm(s.top_margin), "bottom": cm(s.bottom_margin),
                "left": cm(s.left_margin), "right": cm(s.right_margin),
                "header": cm(s.header_distance), "footer": cm(s.footer_distance),
                "gutter": cm(s.gutter),
            },
            "different_first_page": s.different_first_page_header_footer,
            "start_type": str(s.start_type).split(".")[-1].split(" ")[0].lower(),
        })
        for kind, hf in (("header", s.header), ("footer", s.footer)):
            if not hf.is_linked_to_previous or i == 0:
                headers_footers.append(_header_footer(hf, kind, i))
        if s.different_first_page_header_footer:
            headers_footers.append(_header_footer(s.first_page_header, "first_page_header", i))
            headers_footers.append(_header_footer(s.first_page_footer, "first_page_footer", i))

    # body, in document order
    blocks: List[Dict[str, Any]] = []
    p_index = t_index = 0
    paragraphs = doc.paragraphs
    tables = doc.tables
    fonts_used: Counter = Counter()
    colors_used: Counter = Counter()
    styles_used: Counter = Counter()
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            p = paragraphs[p_index]
            runs = [r for r in p.runs if r.text.strip()]
            first = _font_of_run(runs[0]) if runs else None
            for r in runs:
                f = _font_of_run(r)
                if f["name"]:
                    fonts_used[f["name"]] += 1
                if f["color"]:
                    colors_used[f["color"]] += 1
            styles_used[p.style.name] += 1
            pf = p.paragraph_format
            blocks.append({
                "id": f"p{p_index}",
                "type": "paragraph",
                "style": p.style.name,
                "text": short(p.text, 400),
                "alignment": str(pf.alignment).split(".")[-1].split(" ")[0].lower() if pf.alignment is not None else None,
                "is_list": (p._p.pPr is not None and p._p.pPr.numPr is not None) or "list" in p.style.name.lower(),
                "space_before_pt": pf.space_before.pt if pf.space_before else None,
                "space_after_pt": pf.space_after.pt if pf.space_after else None,
                "first_run_font": first,
                "images": _images_in(child, f"p{p_index}"),
                "page_break": any(br.get(qn("w:type")) == "page" for br in child.iter(qn("w:br"))),
            })
            p_index += 1
        elif child.tag == qn("w:tbl"):
            t = tables[t_index]
            rows = []
            for r in t.rows[:8]:
                rows.append([short(c.text, 60) for c in r.cells])
            first_cell_run = next((r for r in t.rows[0].cells[0].paragraphs[0].runs), None) if t.rows else None
            blocks.append({
                "id": f"t{t_index}",
                "type": "table",
                "style": t.style.name if t.style is not None else None,
                "rows": len(t.rows),
                "cols": len(t.columns),
                "borders": _borders(child),
                "header_shading": _cell_shading(t.rows[0].cells[0]) if t.rows else None,
                "header_font": _font_of_run(first_cell_run) if first_cell_run is not None else None,
                "preview": rows,
                "images": _images_in(child, f"t{t_index}"),
            })
            t_index += 1
        elif child.tag == qn("w:sectPr"):
            continue

    body_images = [img for b in blocks for img in b["images"]]
    hf_images = [img for hf in headers_footers for img in hf["images"]]

    styles = {}
    for name in styles_used:
        try:
            styles[name] = _style_font(doc.styles[name])
        except KeyError:
            pass
    try:
        normal = doc.styles["Normal"]
        styles.setdefault("Normal", _style_font(normal))
    except KeyError:
        pass

    headings = [b for b in blocks if b["type"] == "paragraph" and (b["style"].lower().startswith("heading") or b["style"].lower() == "title")]

    return {
        "file_type": "docx",
        "summary": {
            "paragraphs": p_index,
            "tables": t_index,
            "images": len(body_images) + len(hf_images),
            "sections": len(sections),
            "headings": len(headings),
            "has_header": any(hf["text"] or hf["images"] for hf in headers_footers if "header" in hf["kind"]),
            "has_footer": any(hf["text"] or hf["images"] for hf in headers_footers if "footer" in hf["kind"]),
            "has_logo": bool(hf_images) or any(b["images"] for b in blocks[:3]),
        },
        "page_setup": sections,
        "headers_footers": headers_footers,
        "theme": _theme(doc),
        "styles": styles,
        "fonts_used": dict(fonts_used.most_common(10)),
        "colors_used": dict(colors_used.most_common(10)),
        "images": hf_images + body_images,
        "blocks": blocks,
        "core_properties": {
            "title": doc.core_properties.title,
            "author": doc.core_properties.author,
        },
    }
