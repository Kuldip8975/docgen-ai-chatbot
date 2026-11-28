"""Apply edit operations to a PowerPoint deck without touching its design.

Slides are numbered from 1 and shapes are addressed as "s{slide}.sh{shape_id}"
(see the analyzer). Targets are resolved before anything changes, so numbers
always mean the original deck. New slides are duplicates of an existing slide
(keeping its logos, backgrounds and decorations) or built from one of the
template's own slide layouts.

Operations:
  {"op": "replace_text", "find": str, "replace": str, "slide": int?}
  {"op": "set_text", "target": "s2.sh3", "paragraphs": [str | {"text", "level"}]}
  {"op": "add_paragraphs", "target": "s2.sh3", "paragraphs": [...], "after": int?}  (keeps existing text)
  {"op": "set_title", "slide": 2, "text": str}
  {"op": "set_table_cell", "target": "s2.sh7", "row": int, "col": int, "text": str}
  {"op": "add_slide", "like": 3?, "layout": "Title and Content"?, "after": 4?,
       "title": str, "bullets": [str | {"text", "level"}], "notes": str?}
  {"op": "delete_slide", "slide": 3}
  {"op": "move_slide", "slide": 3, "to": 1}
  {"op": "set_notes", "slide": 2, "text": str}
"""
from __future__ import annotations

import re
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

from pptx import Presentation

from app.documents.common import DocumentError
from app.documents.editor.pptx_tools import (
    body_shape,
    delete_slide,
    duplicate_slide,
    move_slide,
    set_shape_paragraphs,
    title_shape,
)
from app.documents.editor.text_runs import replace_in_runs


class PptxEditor:
    def __init__(self, data: bytes):
        self.prs = Presentation(BytesIO(data))
        self.original = list(self.prs.slides)
        self.log: List[str] = []

    def _slide(self, number) -> Any:
        try:
            n = int(number)
        except (TypeError, ValueError):
            raise DocumentError(f"Invalid slide number '{number}'.")
        if not 1 <= n <= len(self.original):
            raise DocumentError(f"Slide {n} does not exist (the deck has {len(self.original)}).")
        return self.original[n - 1]

    def _shape(self, target: str):
        m = re.fullmatch(r"s(\d+)\.sh(\d+)", (target or "").strip())
        if not m:
            raise DocumentError(f"Invalid shape id '{target}' (expected like 's2.sh3').")
        slide = self._slide(m.group(1))
        for shape in slide.shapes:
            if shape.shape_id == int(m.group(2)):
                return shape
        raise DocumentError(f"Shape {target} was not found.")

    def _layout(self, name: str):
        wanted = (name or "").lower().strip()
        layouts = [l for m in self.prs.slide_masters for l in m.slide_layouts]
        for l in layouts:
            if l.name.lower() == wanted:
                return l
        for l in layouts:
            if wanted and wanted in l.name.lower():
                return l
        raise DocumentError(f"Layout '{name}' not found. Available: {', '.join(l.name for l in layouts)}.")

    def apply(self, operations: List[Dict[str, Any]]) -> bytes:
        resolved: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        for op in operations:
            ctx: Dict[str, Any] = {}
            name = op.get("op")
            if name in ("set_text", "set_table_cell", "add_paragraphs"):
                ctx["shape"] = self._shape(op.get("target"))
            if name in ("set_title", "delete_slide", "move_slide", "set_notes"):
                ctx["slide"] = self._slide(op.get("slide"))
            if name == "replace_text" and op.get("slide"):
                ctx["slide"] = self._slide(op["slide"])
            if name == "add_slide":
                if op.get("like"):
                    ctx["like"] = self._slide(op["like"])
                elif op.get("layout"):
                    ctx["layout"] = self._layout(op["layout"])
                else:
                    raise DocumentError("add_slide needs 'like' (a slide number to copy) or 'layout'.")
                if op.get("after") is not None:
                    ctx["after"] = self._slide(op["after"]) if int(op["after"]) > 0 else None
            resolved.append((op, ctx))

        for op, ctx in resolved:
            getattr(self, f"_op_{op.get('op')}", self._unknown)(op, ctx)

        buf = BytesIO()
        self.prs.save(buf)
        return buf.getvalue()

    def _unknown(self, op, _):
        raise DocumentError(f"Unknown operation '{op.get('op')}'.")

    def _index_of(self, slide) -> int:
        return list(self.prs.slides).index(slide)

    def _op_replace_text(self, op, ctx):
        slides = [ctx["slide"]] if "slide" in ctx else list(self.prs.slides)
        total = 0
        for slide in slides:
            for shape in slide.shapes:
                frames = []
                if shape.has_text_frame:
                    frames.append(shape.text_frame)
                if getattr(shape, "has_table", False) and shape.has_table:
                    frames += [c.text_frame for r in shape.table.rows for c in r.cells]
                for tf in frames:
                    for p in tf.paragraphs:
                        total += replace_in_runs(p.runs, op.get("find", ""), op.get("replace", ""), op.get("match_case", True))
        if total == 0:
            raise DocumentError(f"Text '{op.get('find')}' was not found in the deck.")
        self.log.append(f"Replaced '{op.get('find')}' → '{op.get('replace')}' ({total} place{'s' if total != 1 else ''})")

    def _op_set_text(self, op, ctx):
        shape = ctx["shape"]
        if not shape.has_text_frame:
            raise DocumentError(f"Shape {op['target']} has no text.")
        paras = op.get("paragraphs") or ([op["text"]] if "text" in op else [])
        set_shape_paragraphs(shape, paras)
        self.log.append(f"Updated text of {op['target']}")

    def _op_add_paragraphs(self, op, ctx):
        shape = ctx["shape"]
        if not shape.has_text_frame:
            raise DocumentError(f"Shape {op['target']} has no text.")
        existing = [{"text": "".join(r.text for r in p.runs), "level": p.level} for p in shape.text_frame.paragraphs
                    if "".join(r.text for r in p.runs).strip()]
        new = [{"text": p, "level": 0} if isinstance(p, str) else {"text": str(p.get("text", "")), "level": int(p.get("level") or 0)}
               for p in op.get("paragraphs") or []]
        if not new:
            raise DocumentError("add_paragraphs needs 'paragraphs'.")
        after = op.get("after")
        pos = len(existing) if after is None else max(0, min(int(after), len(existing)))
        set_shape_paragraphs(shape, existing[:pos] + new + existing[pos:])
        self.log.append(f"Added {len(new)} paragraph(s) to {op['target']}")

    def _op_set_title(self, op, ctx):
        shape = title_shape(ctx["slide"])
        if shape is None:
            raise DocumentError(f"Slide {op['slide']} has no title.")
        set_shape_paragraphs(shape, [str(op.get("text", ""))])
        self.log.append(f"Changed the title of slide {op['slide']}")

    def _op_set_table_cell(self, op, ctx):
        shape = ctx["shape"]
        if not (getattr(shape, "has_table", False) and shape.has_table):
            raise DocumentError(f"Shape {op['target']} is not a table.")
        tbl = shape.table
        r, c = int(op.get("row", -1)), int(op.get("col", -1))
        if not (0 <= r < len(tbl.rows) and 0 <= c < len(tbl.columns)):
            raise DocumentError(f"Cell ({r}, {c}) is outside the table.")
        tf = tbl.cell(r, c).text_frame
        from types import SimpleNamespace

        set_shape_paragraphs(SimpleNamespace(text_frame=tf), [str(op.get("text", ""))])
        self.log.append(f"Updated cell ({r},{c}) of {op['target']}")

    def _op_add_slide(self, op, ctx):
        if "like" in ctx:
            new = duplicate_slide(self.prs, ctx["like"])
        else:
            new = self.prs.slides.add_slide(ctx["layout"])
        title = title_shape(new)
        if op.get("title") is not None and title is not None:
            set_shape_paragraphs(title, [str(op["title"])])
        bullets = op.get("bullets")
        if bullets is not None:
            body = body_shape(new, exclude=title)
            if body is None:
                raise DocumentError("The chosen slide has no text area for bullets.")
            set_shape_paragraphs(body, bullets)
        if op.get("notes"):
            new.notes_slide.notes_text_frame.text = str(op["notes"])
        if "after" in ctx:
            target_index = 0 if ctx["after"] is None else self._index_of(ctx["after"]) + 1
            move_slide(self.prs, new, target_index)
        self.log.append(f"Added slide '{op.get('title', '')}'")

    def _op_delete_slide(self, op, ctx):
        delete_slide(self.prs, ctx["slide"])
        self.log.append(f"Deleted slide {op['slide']}")

    def _op_move_slide(self, op, ctx):
        move_slide(self.prs, ctx["slide"], int(op.get("to", 1)) - 1)
        self.log.append(f"Moved slide {op['slide']} to position {op.get('to')}")

    def _op_set_notes(self, op, ctx):
        ctx["slide"].notes_slide.notes_text_frame.text = str(op.get("text", ""))
        self.log.append(f"Updated speaker notes of slide {op['slide']}")


def apply_pptx_operations(data: bytes, operations: List[Dict[str, Any]]) -> Tuple[bytes, List[str]]:
    editor = PptxEditor(data)
    out = editor.apply(operations)
    return out, editor.log
