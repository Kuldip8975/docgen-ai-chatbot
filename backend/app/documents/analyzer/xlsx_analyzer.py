"""Deep structure analysis of an Excel workbook.

Per sheet: used range, header row guess, styles of the header and first data row
(font, fill, borders, number format, alignment), column widths, merged cells,
frozen panes, conditional formatting, data validation, Excel tables, images,
charts, print setup, plus a small value preview for the LLM.
"""
from __future__ import annotations

from io import BytesIO
from typing import Any, Dict, List, Optional

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from app.documents.common import short


def _color(c) -> Optional[str]:
    if c is None:
        return None
    try:
        if c.type == "rgb" and isinstance(c.rgb, str) and c.rgb not in ("00000000",):
            return f"#{c.rgb[-6:]}"
        if c.type == "theme":
            return f"theme:{c.theme}"
    except AttributeError:
        pass
    return None


def cell_style(cell) -> Dict[str, Any]:
    f, fill, b, a = cell.font, cell.fill, cell.border, cell.alignment
    return {
        "font": {"name": f.name, "size": f.sz, "bold": f.b, "italic": f.i, "color": _color(f.color)},
        "fill": _color(fill.fgColor) if fill is not None and fill.fill_type == "solid" else None,
        "border": {side: getattr(b, side).style for side in ("left", "right", "top", "bottom") if getattr(b, side) is not None and getattr(b, side).style},
        "number_format": cell.number_format,
        "align": {"horizontal": a.horizontal, "vertical": a.vertical, "wrap": a.wrap_text},
    }


def guess_header_row(ws, scan: int = 15) -> Optional[int]:
    """First row (within `scan`) that has >= 2 text cells and is followed by a non-empty row."""
    for r in range(1, min(ws.max_row, scan) + 1):
        values = [c.value for c in ws[r]]
        texts = [v for v in values if isinstance(v, str) and v.strip()]
        if len(texts) >= 2 and len(texts) >= 0.5 * len([v for v in values if v is not None]):
            nxt = [c.value for c in ws[r + 1]] if r + 1 <= ws.max_row else []
            if any(v is not None for v in nxt):
                return r
    return None


def analyze_xlsx(data: bytes) -> Dict[str, Any]:
    src = BytesIO(data) if isinstance(data, (bytes, bytearray)) else str(data)
    wb = load_workbook(src)  # formulas kept as formulas

    sheets: List[Dict[str, Any]] = []
    for ws in wb.worksheets:
        header_row = guess_header_row(ws)
        widths = {k: round(v.width, 1) for k, v in ws.column_dimensions.items() if v.width}
        heights = {k: round(v.height, 1) for k, v in ws.row_dimensions.items() if v.height}
        preview = []
        for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 15), max_col=min(ws.max_column, 12)):
            preview.append([short(str(c.value), 40) if c.value is not None else "" for c in row])
        formulas = [c.coordinate for row in ws.iter_rows(max_row=min(ws.max_row, 500)) for c in row
                    if isinstance(c.value, str) and c.value.startswith("=")]
        cf = []
        for rng, rules in ws.conditional_formatting._cf_rules.items():
            cf.append({"range": str(rng.sqref), "rules": [r.type for r in rules]})
        header_style = data_style = None
        if header_row:
            first_col = next((c for c in ws[header_row] if c.value is not None), None)
            if first_col is not None:
                header_style = cell_style(first_col)
                if header_row + 1 <= ws.max_row:
                    data_style = cell_style(ws.cell(row=header_row + 1, column=first_col.column))
        sheets.append({
            "name": ws.title,
            "dimensions": ws.dimensions,
            "max_row": ws.max_row,
            "max_column": ws.max_column,
            "header_row": header_row,
            "headers": [c.value for c in ws[header_row]] if header_row else [],
            "header_style": header_style,
            "data_style": data_style,
            "column_widths": widths,
            "row_heights": dict(list(heights.items())[:20]),
            "merged_cells": [str(r) for r in ws.merged_cells.ranges][:50],
            "freeze_panes": ws.freeze_panes,
            "conditional_formatting": cf,
            "data_validations": len(ws.data_validations.dataValidation) if ws.data_validations else 0,
            "tables": [{"name": t.name, "ref": t.ref, "style": t.tableStyleInfo.name if t.tableStyleInfo else None} for t in ws.tables.values()],
            "images": [{"anchor": getattr(getattr(img.anchor, "_from", None), "row", None), "col": getattr(getattr(img.anchor, "_from", None), "col", None)} for img in ws._images],
            "charts": len(ws._charts),
            "formulas": formulas[:30],
            "formula_count": len(formulas),
            "print": {
                "orientation": ws.page_setup.orientation,
                "paper_size": ws.page_setup.paperSize,
                "margins_in": {"left": ws.page_margins.left, "right": ws.page_margins.right, "top": ws.page_margins.top, "bottom": ws.page_margins.bottom},
            },
            "show_gridlines": ws.sheet_view.showGridLines,
            "preview": preview,
        })

    return {
        "file_type": "xlsx",
        "summary": {
            "sheets": len(sheets),
            "images": sum(len(s["images"]) for s in sheets),
            "charts": sum(s["charts"] for s in sheets),
            "formulas": sum(s["formula_count"] for s in sheets),
            "merged_ranges": sum(len(s["merged_cells"]) for s in sheets),
        },
        "defined_names": list(wb.defined_names.keys())[:30] if hasattr(wb.defined_names, "keys") else [],
        "sheets": sheets,
    }


def column_letter(index: int) -> str:
    return get_column_letter(index)
