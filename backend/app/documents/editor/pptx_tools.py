"""Low-level PowerPoint helpers that python-pptx does not provide:
duplicating a slide with its pictures and background, deleting and moving
slides, and replacing a shape's text while keeping paragraph and run formatting."""
from __future__ import annotations

import copy
from typing import List, Optional, Sequence, Union

from pptx.oxml.ns import qn

R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
SKIP_RELS = ("/slideLayout", "/notesSlide")


def duplicate_slide(prs, source, index: Optional[int] = None):
    """Copy a slide (shapes, pictures, charts' links, background) and place it at `index`."""
    new = prs.slides.add_slide(source.slide_layout)
    # drop the placeholders the layout added; we copy the source's shapes instead
    for shape in list(new.shapes):
        shape._element.getparent().remove(shape._element)

    rid_map = {}
    for rid, rel in source.part.rels.items():
        if any(rel.reltype.endswith(s) for s in SKIP_RELS):
            continue
        if rel.is_external:
            rid_map[rid] = new.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
        else:
            rid_map[rid] = new.part.relate_to(rel.target_part, rel.reltype)

    sp_tree = new.shapes._spTree
    for el in source.shapes._spTree.iterchildren():
        tag = el.tag.split("}")[1]
        if tag in ("nvGrpSpPr", "grpSpPr"):
            continue
        sp_tree.append(_remap(copy.deepcopy(el), rid_map))

    src_bg = source._element.cSld.bg
    if src_bg is not None:
        new_cSld = new._element.cSld
        if new_cSld.bg is not None:
            new_cSld.remove(new_cSld.bg)
        new_cSld.insert(0, _remap(copy.deepcopy(src_bg), rid_map))

    if index is not None:
        move_slide(prs, new, index)
    return new


def _remap(element, rid_map):
    for node in element.iter():
        for attr in ("embed", "link", "id", "pict"):
            key = f"{{{R_NS}}}{attr}"
            val = node.get(key)
            if val and val in rid_map:
                node.set(key, rid_map[val])
    return element


def delete_slide(prs, slide) -> None:
    sld_id_lst = prs.slides._sldIdLst
    for sld_id in list(sld_id_lst):
        if prs.part.related_part(sld_id.rId) is slide.part:
            prs.part.drop_rel(sld_id.rId)
            sld_id_lst.remove(sld_id)
            return


def move_slide(prs, slide, new_index: int) -> None:
    sld_id_lst = prs.slides._sldIdLst
    entries = list(sld_id_lst)
    for sld_id in entries:
        if prs.part.related_part(sld_id.rId) is slide.part:
            sld_id_lst.remove(sld_id)
            new_index = max(0, min(new_index, len(entries) - 1))
            sld_id_lst.insert(new_index, sld_id)
            return


ParagraphSpec = Union[str, dict]


def set_shape_paragraphs(shape, paragraphs: Sequence[ParagraphSpec]) -> None:
    """Replace the text of a shape. Each new paragraph copies the formatting of the
    existing paragraph at the same position (or the last one at the same level),
    so bullets, indents, fonts and colors stay exactly as designed."""
    tf = shape.text_frame
    txBody = tf._txBody
    old = list(txBody.iterchildren(qn("a:p")))
    specs = [{"text": p, "level": None} if isinstance(p, str) else {"text": str(p.get("text", "")), "level": p.get("level")} for p in paragraphs]
    if not specs:
        specs = [{"text": "", "level": None}]

    def level_of(p_el) -> int:
        pPr = p_el.find(qn("a:pPr"))
        return int(pPr.get("lvl", 0)) if pPr is not None else 0

    with_text = [p for p in old if p.find(qn("a:r")) is not None] or old

    def prototype(i: int, level: Optional[int]):
        wanted = level or 0
        positional = with_text[min(i, len(with_text) - 1)]
        if level_of(positional) == wanted:
            return positional
        same = [p for p in with_text if level_of(p) == wanted]
        return same[0] if same else positional

    new_elements = []
    for i, spec in enumerate(specs):
        proto = prototype(i, spec["level"])
        p = copy.deepcopy(proto)
        runs = p.findall(qn("a:r"))
        for extra in runs[1:]:
            p.remove(extra)
        for fld in p.findall(qn("a:fld")):
            p.remove(fld)
        for br in p.findall(qn("a:br")):
            p.remove(br)
        if runs:
            runs[0].find(qn("a:t")).text = spec["text"]
        else:
            r = p.makeelement(qn("a:r"), {})
            end = p.find(qn("a:endParaRPr"))
            if end is not None:
                rpr = copy.deepcopy(end)
                rpr.tag = qn("a:rPr")
                r.append(rpr)
            t = r.makeelement(qn("a:t"), {})
            t.text = spec["text"]
            r.append(t)
            if end is not None:
                end.addprevious(r)
            else:
                p.append(r)
        if spec["level"] is not None:
            pPr = p.find(qn("a:pPr"))
            if pPr is None:
                pPr = p.makeelement(qn("a:pPr"), {})
                p.insert(0, pPr)
            if spec["level"]:
                pPr.set("lvl", str(int(spec["level"])))
            elif "lvl" in pPr.attrib:
                del pPr.attrib["lvl"]
        new_elements.append(p)

    for p in old:
        txBody.remove(p)
    for p in new_elements:
        txBody.append(p)


def text_shapes(slide) -> List:
    return [s for s in slide.shapes if s.has_text_frame]


def title_shape(slide):
    if slide.shapes.title is not None:
        return slide.shapes.title
    # no title placeholder: the text shape nearest the top with the largest font
    best, best_key = None, None
    for s in text_shapes(slide):
        if not s.text_frame.text.strip():
            continue
        size = 0
        for p in s.text_frame.paragraphs:
            for r in p.runs:
                if r.font.size:
                    size = max(size, r.font.size.pt)
        key = (-(size or 0), s.top or 0)
        if best_key is None or key < best_key:
            best, best_key = s, key
    return best


def body_shape(slide, exclude=None):
    """The main text area: body/object placeholder, else the largest other text shape."""
    for s in slide.placeholders:
        try:
            ph_type = str(s.placeholder_format.type)
        except ValueError:
            continue
        if s is not exclude and any(k in ph_type for k in ("BODY", "OBJECT", "SUBTITLE")) and s.has_text_frame:
            return s
    candidates = [s for s in text_shapes(slide) if s is not exclude and s.shape_id != getattr(exclude, "shape_id", None)]
    candidates = [s for s in candidates if (s.width or 0) * (s.height or 0) > 0]
    if not candidates:
        return None
    return max(candidates, key=lambda s: (s.width or 0) * (s.height or 0))
