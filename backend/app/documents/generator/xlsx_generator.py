"""Generate new spreadsheet content inside an existing workbook's design.

The first spec sheet is written into the template's own sheet in place, so its
logo images, charts, title rows, column widths, freeze panes, print setup and
conditional formatting survive. The header row keeps its style (extra columns copy
the last header cell's style and width), data rows copy the style of the first data
row, and Excel tables are resized to the new data. Extra spec sheets are copies of
that sheet.

Spec: {"sheets": [{"name": str?, "title": str?, "headers": [str], "rows": [[...]]}]}
"""
from __future__ import annotations

from io import BytesIO
from typing import Any, Dict, List

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.documents.analyzer.xlsx_analyzer import guess_header_row
from app.documents.common import DocumentError
from app.documents.editor.xlsx_editor import coerce, copy_style, last_data_row


def _write_sheet(ws, spec: Dict[str, Any]) -> None:
    headers = [str(h) for h in spec.get("headers") or []]
    rows = [list(r) for r in spec.get("rows") or []]
    header_row = guess_header_row(ws) or 1
    first_data = header_row + 1
    ncols = max([len(headers)] + [len(r) for r in rows] + [1])

    # title: the first text cell above the header row (e.g. a merged report title)
    if spec.get("title") and header_row > 1:
        for r in range(1, header_row):
            cell = next((c for c in ws[r] if isinstance(c.value, str) and c.value.strip()), None)
            if cell is not None:
                cell.value = spec["title"]
                break

    header_cells = [c for c in ws[header_row]]
    old_headers = {c.column: c.value for c in header_cells}
    last_header = max((c.column for c in header_cells if c.value not in (None, "")), default=1)
    data_proto = {c.column: c for c in ws[first_data]} if first_data <= ws.max_row else {}
    last_width = ws.column_dimensions[get_column_letter(last_header)].width

    old_last = last_data_row(ws)
    # clear old data (values only; styles stay for reuse)
    for r in range(first_data, max(old_last, first_data) + 1):
        for c in range(1, max(ws.max_column, ncols) + 1):
            if r > first_data or c > ncols:
                ws.cell(row=r, column=c).value = None

    if headers:
        for c in range(1, ncols + 1):
            cell = ws.cell(row=header_row, column=c)
            if c > last_header:
                copy_style(ws.cell(row=header_row, column=last_header), cell)
                if last_width:
                    ws.column_dimensions[get_column_letter(c)].width = last_width
            cell.value = headers[c - 1] if c - 1 < len(headers) else None
        for c in range(ncols + 1, last_header + 1):
            ws.cell(row=header_row, column=c).value = None

    height = ws.row_dimensions[first_data].height
    for r_off, values in enumerate(rows):
        r = first_data + r_off
        for c in range(1, ncols + 1):
            dst = ws.cell(row=r, column=c)
            src = data_proto.get(c) or data_proto.get(min(c, max(data_proto))) if data_proto else None
            if src is not None and src is not dst:
                copy_style(src, dst)
            dst.value = coerce(values[c - 1]) if c - 1 < len(values) else None
        if height:
            ws.row_dimensions[r].height = height
    from openpyxl.styles import Alignment as _A, Border as _B, Font as _F, PatternFill as _P

    for r in range(first_data + len(rows), old_last + 1):
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(row=r, column=c)
            cell.value = None
            # leftover template rows: drop their borders/fills so no empty styled rows remain
            cell.border, cell.fill, cell.font, cell.alignment = _B(), _P(), _F(), _A()
            cell.number_format = "General"

    new_last = first_data + max(len(rows), 1) - 1

    # conditional formatting: keep a rule only where the column still holds the same header,
    # and stretch it over the new data rows
    from openpyxl.utils import range_boundaries

    cf = ws.conditional_formatting
    for rng in list(cf._cf_rules.keys()):
        rules = cf._cf_rules.pop(rng)
        kept = []
        for part in str(rng.sqref).split():
            min_col, min_row, max_col, max_row = range_boundaries(part)
            same_header = all(old_headers.get(c) == ws.cell(row=header_row, column=c).value for c in range(min_col, max_col + 1))
            if min_row >= first_data and same_header:
                kept.append(f"{get_column_letter(min_col)}{first_data}:{get_column_letter(max_col)}{new_last}")
            elif min_row < first_data:
                kept.append(part)
        if kept:
            for rule in rules:
                ws.conditional_formatting.add(" ".join(kept), rule)
    for table in ws.tables.values():
        table.ref = f"A{header_row}:{get_column_letter(ncols)}{new_last}"
        if table.autoFilter is not None:
            table.autoFilter.ref = table.ref
        table.tableColumns = []
        from openpyxl.worksheet.table import TableColumn

        for i in range(ncols):
            name = headers[i] if i < len(headers) else f"Column{i + 1}"
            table.tableColumns.append(TableColumn(id=i + 1, name=str(name)))
    if ws.auto_filter and ws.auto_filter.ref:
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(ncols)}{new_last}"


def generate_xlsx(template: bytes, spec: Dict[str, Any]) -> bytes:
    sheets = spec.get("sheets") or []
    if not sheets:
        raise DocumentError("There is no sheet data to write.")
    wb = load_workbook(BytesIO(template))
    base = wb.worksheets[0]
    targets = [base]
    for extra in sheets[1:]:
        targets.append(wb.copy_worksheet(base))
    for ws, s in zip(targets, sheets):
        if s.get("name"):
            ws.title = str(s["name"])[:31]
        _write_sheet(ws, s)
    # drop other template sheets that would otherwise carry stale data
    for ws in list(wb.worksheets):
        if ws not in targets:
            wb.remove(ws)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def blank_xlsx_template() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws["A1"] = "Report"
    ws["A1"].font = Font(bold=True, size=14, color="1F3864")
    thin = Side(style="thin", color="BFBFBF")
    for c in range(1, 5):
        h = ws.cell(row=3, column=c, value=f"Column {c}")
        h.font = Font(bold=True, color="FFFFFF")
        h.fill = PatternFill("solid", fgColor="1F3864")
        h.alignment = Alignment(horizontal="center", vertical="center")
        h.border = Border(left=thin, right=thin, top=thin, bottom=thin)
        d = ws.cell(row=4, column=c, value="value")
        d.border = Border(left=thin, right=thin, top=thin, bottom=thin)
        ws.column_dimensions[get_column_letter(c)].width = 18
    ws.freeze_panes = "A4"
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
