"""Insert rows in the middle of a sheet the way Excel does, keeping the workbook consistent.

openpyxl's `insert_rows` only moves cell values and styles. Everything that points at rows
(formulas, merged cells, conditional formatting, data validation, defined names, chart
anchors and chart series, row heights) is shifted here as well. A range that ends right
above the insertion point (e.g. `SUM(C4:C6)` with new rows at 7, just above a totals row)
grows to include the new rows, so totals stay correct.

Only references on the edited sheet are rewritten. References from other sheets into it
are left as they are (they are rare in templates and Excel itself asks about them).
"""
from __future__ import annotations

import re
from typing import Callable, List, Optional

from openpyxl.formula.translate import Translator
from openpyxl.utils import get_column_letter
from openpyxl.utils.cell import range_boundaries

# A1 ranges and single cells, not preceded by a sheet name ("Other!A1") or part of a name/function
_RANGE = re.compile(r"(?<![A-Za-z0-9_!'.])(\$?[A-Z]{1,3}\$?)(\d+):(\$?[A-Z]{1,3}\$?)(\d+)(?![\d(A-Za-z_])")
_CELL = re.compile(r"(?<![A-Za-z0-9_!'.:$])(\$?[A-Z]{1,3}\$?)(\d+)(?![\d(A-Za-z_:])")
_STRING = re.compile(r'"[^"]*"')


def _shift_range_rows(r1: int, r2: int, at: int, n: int) -> tuple[int, int]:
    if r1 >= at:
        return r1 + n, r2 + n
    if r2 >= at - 1:  # range crosses the insertion point or ends right above it: grow
        return r1, r2 + n
    return r1, r2


def shift_formula(formula: str, at: int, n: int) -> str:
    """Rewrite same-sheet row references of a formula for `n` rows inserted before row `at`."""
    if not isinstance(formula, str) or not formula.startswith("="):
        return formula
    strings: List[str] = []

    def keep(m):  # protect string literals
        strings.append(m.group(0))
        return f"\x00{len(strings) - 1}\x00"

    text = _STRING.sub(keep, formula)

    def rng(m):
        r1, r2 = _shift_range_rows(int(m.group(2)), int(m.group(4)), at, n)
        return f"{m.group(1)}{r1}:{m.group(3)}{r2}"

    def cell(m):
        row = int(m.group(2))
        return f"{m.group(1)}{row + n if row >= at else row}"

    # placeholders keep shifted ranges from being shifted again as single cells
    ranges: List[str] = []

    def stash(m):
        ranges.append(rng(m))
        return f"\x01{len(ranges) - 1}\x01"

    text = _RANGE.sub(stash, text)
    text = _CELL.sub(cell, text)
    text = re.sub("\x01(\\d+)\x01", lambda m: ranges[int(m.group(1))], text)
    return re.sub("\x00(\\d+)\x00", lambda m: strings[int(m.group(1))], text)


def _shift_sqref(sqref: str, at: int, n: int) -> str:
    parts = []
    for part in str(sqref).split():
        c1, r1, c2, r2 = range_boundaries(part)
        r1, r2 = _shift_range_rows(r1, r2, at, n)
        a, b = f"{get_column_letter(c1)}{r1}", f"{get_column_letter(c2)}{r2}"
        parts.append(a if a == b else f"{a}:{b}")
    return " ".join(parts)


def _shift_qualified(ref: str, sheet: str, at: int, n: int) -> str:
    """'Budget'!$E$4:$E$6 → shifted when it points at `sheet`."""
    def one(m):
        name = m.group(1).strip("'")
        if name != sheet:
            return m.group(0)
        body = m.group(2)
        r = re.fullmatch(r"(\$?[A-Z]{1,3}\$?)(\d+)(?::(\$?[A-Z]{1,3}\$?)(\d+))?", body)
        if not r:
            return m.group(0)
        if r.group(3):
            r1, r2 = _shift_range_rows(int(r.group(2)), int(r.group(4)), at, n)
            body = f"{r.group(1)}{r1}:{r.group(3)}{r2}"
        else:
            row = int(r.group(2))
            body = f"{r.group(1)}{row + n if row >= at else row}"
        return f"{m.group(1)}!{body}"

    return re.sub(r"('[^']+'|[A-Za-z0-9_.]+)!(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)", one, ref)


def insert_rows(wb, ws, at: int, rows: List[list], copy_style: Callable, coerce: Callable,
                proto_row: Optional[int] = None) -> None:
    n = len(rows)
    if n == 0:
        return
    proto_row = proto_row or max(1, at - 1)
    width = max(ws.max_column, max((len(r) for r in rows), default=0))
    proto = [ws.cell(row=proto_row, column=c) for c in range(1, width + 1)]
    proto_values = [p.value for p in proto]
    proto_height = ws.row_dimensions[proto_row].height

    merged = [str(m) for m in ws.merged_cells.ranges]
    for m in merged:
        ws.unmerge_cells(m)
    heights = {r: d.height for r, d in ws.row_dimensions.items() if r >= at and d.height}

    ws.insert_rows(at, n)

    # formulas on this sheet (the moved ones still carry their old references)
    for row in ws.iter_rows():
        for c in row:
            if isinstance(c.value, str) and c.value.startswith("="):
                c.value = shift_formula(c.value, at, n)
    for m in merged:
        ws.merge_cells(_shift_sqref(m, at, n))
    for r in sorted(heights, reverse=True):
        ws.row_dimensions[r + n].height = heights[r]
        ws.row_dimensions[r].height = None

    # the new rows: style and height of the row above, values given, empty cells inherit its formulas
    for i, values in enumerate(rows):
        r = at + i
        for c in range(1, width + 1):
            dst = ws.cell(row=r, column=c)
            copy_style(proto[c - 1], dst)
            value = values[c - 1] if c - 1 < len(values) else None
            src_value = proto_values[c - 1]
            if value in (None, "") and isinstance(src_value, str) and src_value.startswith("="):
                origin = f"{get_column_letter(c)}{proto_row}"
                dst.value = Translator(src_value, origin=origin).translate_formula(dst.coordinate)
            else:
                dst.value = coerce(value)
        if proto_height:
            ws.row_dimensions[r].height = proto_height

    cf = ws.conditional_formatting
    for rng in list(cf._cf_rules.keys()):
        new = _shift_sqref(rng.sqref, at, n)
        if new != str(rng.sqref):
            for rule in cf._cf_rules.pop(rng):
                ws.conditional_formatting.add(new, rule)
    if ws.data_validations:
        for dv in ws.data_validations.dataValidation:
            dv.sqref = type(dv.sqref)(_shift_sqref(str(dv.sqref), at, n))
    for table in ws.tables.values():
        table.ref = _shift_sqref(table.ref, at, n).replace(" ", "")
        if table.autoFilter is not None:
            table.autoFilter.ref = table.ref
    for dn in list(wb.defined_names.values()):
        if dn.attr_text:
            dn.attr_text = _shift_qualified(dn.attr_text, ws.title, at, n)
    for chart in getattr(ws, "_charts", []):
        anchor = getattr(chart.anchor, "_from", None)
        if anchor is not None and anchor.row >= at - 1:
            anchor.row += n
            to = getattr(chart.anchor, "to", None)
            if to is not None:
                to.row += n
        for s in chart.series:
            for ref in (getattr(s, "val", None), getattr(s, "cat", None), getattr(s, "tx", None)):
                for attr in ("numRef", "strRef"):
                    r = getattr(ref, attr, None) if ref is not None else None
                    if r is not None and getattr(r, "f", None):
                        r.f = _shift_qualified(r.f, ws.title, at, n)
