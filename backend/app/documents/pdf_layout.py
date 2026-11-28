"""Re-lay out PDF pages onto a standard paper size (A4, A3, Letter, Legal), portrait
or landscape, with 1, 2 or 4 source pages per sheet ("handouts").

Source pages are placed as vector content (pypdf transformations), scaled to fit
their cell and centred inside the margins, so slides keep their exact design and
stay sharp at any zoom. Nothing is rasterised.
"""
from __future__ import annotations

import io
from typing import Dict, List, Tuple

from pypdf import PageObject, PdfReader, PdfWriter, Transformation

from app.documents.common import DocumentError

MM = 72 / 25.4
PAPER_MM: Dict[str, Tuple[float, float]] = {"A4": (210, 297), "A3": (297, 420), "LETTER": (215.9, 279.4), "LEGAL": (215.9, 355.6)}


def paper_points(size: str, orientation: str) -> Tuple[float, float]:
    key = (size or "A4").upper()
    if key not in PAPER_MM:
        raise DocumentError(f"Unknown paper size '{size}'. Use A4, A3, Letter or Legal.")
    w, h = (v * MM for v in PAPER_MM[key])
    return (h, w) if orientation == "landscape" else (w, h)


def _cells(per_page: int, width: float, height: float, margin: float, gap: float, orientation: str) -> List[Tuple[float, float, float, float]]:
    """Cell rectangles (x, y, w, h) in reading order (top to bottom, left to right)."""
    if per_page == 1:
        cols, rows = 1, 1
    elif per_page == 2:
        cols, rows = (2, 1) if orientation == "landscape" else (1, 2)
    elif per_page == 4:
        cols, rows = 2, 2
    else:
        raise DocumentError("Pages per sheet must be 1, 2 or 4.")
    cw = (width - 2 * margin - gap * (cols - 1)) / cols
    ch = (height - 2 * margin - gap * (rows - 1)) / rows
    cells = []
    for r in range(rows):
        for c in range(cols):
            x = margin + c * (cw + gap)
            y = height - margin - (r + 1) * ch - r * gap  # PDF origin is bottom-left
            cells.append((x, y, cw, ch))
    return cells


def relayout(pdf: bytes, size: str = "A4", orientation: str = "portrait", per_page: int = 1,
             margin_mm: float = 10, frame: bool = False) -> bytes:
    reader = PdfReader(io.BytesIO(pdf))
    if not reader.pages:
        raise DocumentError("The PDF has no pages.")
    width, height = paper_points(size, orientation)
    cells = _cells(per_page, width, height, margin_mm * MM, 6 * MM, orientation)
    writer = PdfWriter()
    sources = list(reader.pages)
    rects: List[Tuple[float, float, float, float]] = []
    for start in range(0, len(sources), per_page):
        sheet = PageObject.create_blank_page(width=width, height=height)
        for src, (x, y, cw, ch) in zip(sources[start:start + per_page], cells):
            if src.rotation:
                src.transfer_rotation_to_content()
            box = src.mediabox
            sw, sh = float(box.width), float(box.height)
            scale = min(cw / sw, ch / sh)
            tx = x + (cw - sw * scale) / 2 - float(box.left) * scale
            ty = y + (ch - sh * scale) / 2 - float(box.bottom) * scale
            sheet.merge_transformed_page(src, Transformation().scale(scale).translate(tx, ty))
            if frame:
                rects.append((tx + float(box.left) * scale, ty + float(box.bottom) * scale, sw * scale, sh * scale))
        if frame and rects:
            _draw_frames(sheet, rects)
            rects.clear()
        writer.add_page(sheet)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _draw_frames(sheet: PageObject, rects: List[Tuple[float, float, float, float]]) -> None:
    """Thin grey border around each placed page, so white slides stay visible on white paper."""
    from pypdf.generic import ContentStream, DecodedStreamObject

    ops = "q 0.72 0.74 0.78 RG 0.6 w " + " ".join(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re S" for x, y, w, h in rects) + " Q"
    stream = DecodedStreamObject()
    stream.set_data(ops.encode())
    overlay = PageObject.create_blank_page(width=float(sheet.mediabox.width), height=float(sheet.mediabox.height))
    overlay.replace_contents(ContentStream(stream, None))
    sheet.merge_page(overlay)


def page_sizes_mm(pdf: bytes) -> List[Tuple[int, int]]:
    reader = PdfReader(io.BytesIO(pdf))
    return [(round(float(p.mediabox.width) / MM), round(float(p.mediabox.height) / MM)) for p in reader.pages]
