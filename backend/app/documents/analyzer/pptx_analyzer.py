"""Deep structure analysis of a PowerPoint deck.

Captures slide size, theme colors/fonts, every slide master and layout with its
placeholders and decorative shapes (logos, bars), and every slide's shapes with
type, position, size, text, font and fill. Shapes get stable ids
"s{slide}.sh{shape_id}" that the editor uses.
"""
from __future__ import annotations

from io import BytesIO
from typing import Any, Dict, List, Optional

from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER

from app.documents.common import cm, color_hex, short

A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def _shape_kind(shape) -> str:
    if shape.is_placeholder:
        try:
            return f"placeholder:{str(shape.placeholder_format.type).split('.')[-1].split(' ')[0].lower()}"
        except ValueError:
            return "placeholder"
    st = shape.shape_type
    if st == MSO_SHAPE_TYPE.PICTURE:
        return "picture"
    if shape.has_chart if hasattr(shape, "has_chart") else False:
        return "chart"
    if shape.has_table if hasattr(shape, "has_table") else False:
        return "table"
    if st == MSO_SHAPE_TYPE.GROUP:
        return "group"
    if st == MSO_SHAPE_TYPE.TEXT_BOX:
        return "text_box"
    if st == MSO_SHAPE_TYPE.AUTO_SHAPE:
        return "shape"
    if st == MSO_SHAPE_TYPE.LINE:
        return "line"
    return str(st).split(".")[-1].split(" ")[0].lower() if st else "unknown"


def _first_run_font(shape) -> Optional[Dict[str, Any]]:
    if not shape.has_text_frame:
        return None
    for p in shape.text_frame.paragraphs:
        for r in p.runs:
            if r.text.strip():
                f = r.font
                return {
                    "name": f.name,
                    "size_pt": f.size.pt if f.size else None,
                    "bold": f.bold,
                    "italic": f.italic,
                    "color": color_hex(f.color) if f.color and f.color.type is not None else None,
                }
    return None


def _fill(shape) -> Optional[str]:
    try:
        fill = shape.fill
        if fill.type is not None and fill.type == 1:  # solid
            return color_hex(fill.fore_color)
    except (AttributeError, TypeError, ValueError, NotImplementedError):
        pass
    return None


def _shape_info(shape, slide_no: Optional[int]) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "id": f"s{slide_no}.sh{shape.shape_id}" if slide_no else f"sh{shape.shape_id}",
        "name": shape.name,
        "kind": _shape_kind(shape),
        "left_cm": cm(shape.left), "top_cm": cm(shape.top),
        "width_cm": cm(shape.width), "height_cm": cm(shape.height),
        "rotation": getattr(shape, "rotation", 0) or 0,
    }
    if shape.has_text_frame and shape.text_frame.text.strip():
        paras = [p for p in shape.text_frame.paragraphs]
        info["paragraphs"] = [{"level": p.level, "text": short("".join(r.text for r in p.runs), 200)} for p in paras if "".join(r.text for r in p.runs).strip()]
        info["font"] = _first_run_font(shape)
    if getattr(shape, "has_table", False) and shape.has_table:
        tbl = shape.table
        info["table"] = {
            "rows": len(tbl.rows), "cols": len(tbl.columns),
            "preview": [[short(c.text, 40) for c in r.cells] for r in list(tbl.rows)[:6]],
        }
    if info["kind"] == "picture":
        try:
            info["image"] = {"content_type": shape.image.content_type, "px": list(shape.image.size)}
        except (AttributeError, ValueError):
            pass
    fill = _fill(shape)
    if fill:
        info["fill"] = fill
    return info


def _theme(prs) -> Dict[str, Any]:
    master = prs.slide_masters[0]
    for rel in master.part.rels.values():
        if rel.reltype.endswith("/theme"):
            root = etree.fromstring(rel.target_part.blob)
            colors = {}
            scheme = root.find(f".//{{{A}}}clrScheme")
            if scheme is not None:
                for c in scheme:
                    if len(c):
                        val = c[0].get("lastClr") or c[0].get("val")
                        colors[c.tag.split("}")[1]] = f"#{val}" if val else None
            major = root.find(f".//{{{A}}}majorFont/{{{A}}}latin")
            minor = root.find(f".//{{{A}}}minorFont/{{{A}}}latin")
            return {
                "colors": colors,
                "heading_font": major.get("typeface") if major is not None else None,
                "body_font": minor.get("typeface") if minor is not None else None,
            }
    return {}


def _background(slide_like) -> Optional[str]:
    try:
        bg = slide_like.background.fill
        if bg.type == 1:
            return color_hex(bg.fore_color)
    except (AttributeError, TypeError, ValueError, NotImplementedError):
        pass
    return None


def analyze_pptx(data: bytes) -> Dict[str, Any]:
    prs = Presentation(BytesIO(data) if isinstance(data, (bytes, bytearray)) else str(data))

    masters = []
    for m_i, master in enumerate(prs.slide_masters):
        layouts = []
        for l_i, layout in enumerate(master.slide_layouts):
            layouts.append({
                "index": l_i,
                "name": layout.name,
                "placeholders": [
                    {"idx": ph.placeholder_format.idx,
                     "type": str(ph.placeholder_format.type).split(".")[-1].split(" ")[0].lower(),
                     "left_cm": cm(ph.left), "top_cm": cm(ph.top), "width_cm": cm(ph.width), "height_cm": cm(ph.height)}
                    for ph in layout.placeholders
                ],
                "decorations": [_shape_info(s, None) for s in layout.shapes if not s.is_placeholder],
            })
        masters.append({
            "index": m_i,
            "name": master.name,
            "background": _background(master),
            "decorations": [_shape_info(s, None) for s in master.shapes if not s.is_placeholder],
            "layouts": layouts,
        })

    slides = []
    pictures = []
    for no, slide in enumerate(prs.slides, start=1):
        shapes = [_shape_info(s, no) for s in slide.shapes]
        pictures += [{"slide": no, **{k: s[k] for k in ("id", "name", "left_cm", "top_cm", "width_cm", "height_cm")}} for s in shapes if s["kind"] == "picture"]
        title = slide.shapes.title.text if slide.shapes.title is not None and slide.shapes.title.has_text_frame else ""
        notes = slide.notes_slide.notes_text_frame.text if slide.has_notes_slide else ""
        slides.append({
            "number": no,
            "layout": slide.slide_layout.name,
            "title": short(title, 120),
            "background": _background(slide) if not slide.follow_master_background else "master",
            "shapes": shapes,
            "notes": short(notes, 200),
        })
    for m in masters:
        pictures += [{"slide": "master", **{k: s[k] for k in ("id", "name", "left_cm", "top_cm", "width_cm", "height_cm")}} for s in m["decorations"] if s["kind"] == "picture"]

    fonts = {}
    for s in slides:
        for sh in s["shapes"]:
            name = (sh.get("font") or {}).get("name")
            if name:
                fonts[name] = fonts.get(name, 0) + 1

    return {
        "file_type": "pptx",
        "summary": {
            "slides": len(slides),
            "masters": len(masters),
            "layouts": sum(len(m["layouts"]) for m in masters),
            "pictures": len(pictures),
            "has_logo": bool(pictures),
            "tables": sum(1 for s in slides for sh in s["shapes"] if "table" in sh),
        },
        "slide_size_cm": {"width": cm(prs.slide_width), "height": cm(prs.slide_height)},
        "theme": _theme(prs),
        "fonts_used": fonts,
        "masters": masters,
        "pictures": pictures,
        "slides": slides,
    }
