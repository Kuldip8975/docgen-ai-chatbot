"""Apply edit operations to an Excel workbook while keeping its formatting.

Writing a value never touches the cell's style. New rows copy the style (font,
fill, border, number format, alignment, protection) and the height of the last
data row, formulas from that row are translated to the new row, and Excel tables
and conditional formatting ranges grow to include the new rows.

Operations:
  {"op": "set_cell", "sheet": str, "cell": "B4", "value": any}
  {"op": "set_range", "sheet": str, "start": "A5", "rows": [[...], ...]}
  {"op": "append_rows", "sheet": str, "rows": [[...], ...]}
  {"op": "insert_rows", "sheet": str, "before": int, "rows": [[...], ...]}   (e.g. above a totals row)
  {"op": "delete_rows", "sheet": str, "start": int, "count": int}
  {"op": "replace_text", "find": str, "replace": str, "sheet": str?}
  {"op": "rename_sheet", "sheet": str, "name": str}
  {"op": "add_sheet", "name": str, "like": str, "rows": [[...]]?, "keep_header": bool?}
"""
from __future__ import annotations

import copy
import re
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

from openpyxl import load_workbook
from openpyxl.formula.translate import Translator
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.utils.cell import coordinate_from_string, range_boundaries

from app.documents.analyzer.xlsx_analyzer import guess_header_row
from app.documents.common import DocumentError

_NUMBER = re.compile(r"^-?\d+(?:,\d{3})*(?:\.\d+)?$")


def coerce(value: Any) -> Any:
    """Turn LLM strings into proper Excel values ("1,200" → 1200, "45%" → 0.45)."""
    if not isinstance(value, str):
        return value
    v = value.strip()
    if v.startswith("="):
        return v
    if _NUMBER.match(v):
        num = float(v.replace(",", ""))
        return int(num) if num.is_integer() else num
    if v.endswith("%") and _NUMBER.match(v[:-1].strip()):
        return float(v[:-1].replace(",", "")) / 100
    return value


def copy_style(src, dst) -> None:
    if src.has_style:
        dst.font = copy.copy(src.font)
        dst.fill = copy.copy(src.fill)
        dst.border = copy.copy(src.border)
        dst.number_format = src.number_format
        dst.alignment = copy.copy(src.alignment)
        dst.protection = copy.copy(src.protection)


def last_data_row(ws) -> int:
    for r in range(ws.max_row, 0, -1):
        if any(c.value not in (None, "") for c in ws[r]):
            return r
    return 0


class XlsxEditor:
    def __init__(self, data: bytes):
        self.wb = load_workbook(BytesIO(data))
        self.log: List[str] = []

    def _ws(self, name: Optional[str]):
        if not name:
            return self.wb.worksheets[0]
        if name in self.wb.sheetnames:
            return self.wb[name]
        for ws in self.wb.worksheets:
            if ws.title.lower() == str(name).lower():
                return ws
        raise DocumentError(f"Sheet '{name}' not found. Sheets: {', '.join(self.wb.sheetnames)}.")

    def apply(self, operations: List[Dict[str, Any]]) -> bytes:
        for op in operations:  # validate first so a bad op changes nothing
            if op.get("op") not in {"set_cell", "set_range", "append_rows", "insert_rows", "delete_rows", "replace_text",
                                    "rename_sheet", "add_sheet"}:
                raise DocumentError(f"Unknown operation '{op.get('op')}'.")
            if op.get("op") == "insert_rows" and not (isinstance(op.get("before"), int) and op["before"] >= 2):
                raise DocumentError("insert_rows needs 'before': the row number the new rows go above (2 or more).")
            if op.get("op") in {"set_cell", "set_range", "append_rows", "insert_rows", "delete_rows", "rename_sheet"}:
                self._ws(op.get("sheet"))
            if op.get("op") == "add_sheet":
                self._ws(op.get("like"))
        for op in operations:
            getattr(self, f"_op_{op['op']}")(op)
        buf = BytesIO()
        self.wb.save(buf)
        return buf.getvalue()

    def _op_set_cell(self, op):
        ws = self._ws(op.get("sheet"))
        try:
            cell = ws[op["cell"]]
        except (KeyError, ValueError, TypeError) as exc:
            raise DocumentError(f"Invalid cell '{op.get('cell')}'.") from exc
        cell.value = coerce(op.get("value"))
        self.log.append(f"{ws.title}!{op['cell']} = {op.get('value')}")

    def _op_set_range(self, op):
        ws = self._ws(op.get("sheet"))
        col_letter, row = coordinate_from_string(op.get("start", "A1"))
        col = column_index_from_string(col_letter)
        rows = op.get("rows") or []
        for r_off, values in enumerate(rows):
            for c_off, value in enumerate(values):
                ws.cell(row=row + r_off, column=col + c_off).value = coerce(value)
        self.log.append(f"Wrote {len(rows)} row(s) at {ws.title}!{op.get('start')}")

    def _op_append_rows(self, op):
        ws = self._ws(op.get("sheet"))
        rows = op.get("rows") or []
        proto_row = last_data_row(ws)
        if proto_row == 0:
            raise DocumentError(f"Sheet '{ws.title}' is empty; use set_range instead.")
        width = max(ws.max_column, max((len(r) for r in rows), default=0))
        height = ws.row_dimensions[proto_row].height
        for i, values in enumerate(rows, start=1):
            r = proto_row + i
            for c in range(1, width + 1):
                src = ws.cell(row=proto_row, column=c)
                dst = ws.cell(row=r, column=c)
                copy_style(src, dst)
                value = values[c - 1] if c - 1 < len(values) else None
                if value in (None, "") and isinstance(src.value, str) and src.value.startswith("="):
                    dst.value = Translator(src.value, origin=src.coordinate).translate_formula(dst.coordinate)
                else:
                    dst.value = coerce(value)
            if height:
                ws.row_dimensions[r].height = height
        new_last = proto_row + len(rows)
        self._grow_ranges(ws, proto_row, new_last)
        self.log.append(f"Appended {len(rows)} row(s) to '{ws.title}' with the existing row style")

    def _grow_ranges(self, ws, old_last: int, new_last: int) -> None:
        for table in ws.tables.values():
            min_col, min_row, max_col, max_row = range_boundaries(table.ref)
            if max_row == old_last:
                table.ref = f"{get_column_letter(min_col)}{min_row}:{get_column_letter(max_col)}{new_last}"
                if table.autoFilter is not None:
                    table.autoFilter.ref = table.ref
        cf = ws.conditional_formatting
        for rng in list(cf._cf_rules.keys()):
            new_parts = []
            changed = False
            for part in str(rng.sqref).split():
                min_col, min_row, max_col, max_row = range_boundaries(part)
                if max_row == old_last:
                    part = f"{get_column_letter(min_col)}{min_row}:{get_column_letter(max_col)}{new_last}"
                    changed = True
                new_parts.append(part)
            if changed:
                rules = cf._cf_rules.pop(rng)
                for rule in rules:
                    ws.conditional_formatting.add(" ".join(new_parts), rule)

    def _op_insert_rows(self, op):
        from app.documents.editor.xlsx_insert import insert_rows

        ws = self._ws(op.get("sheet"))
        rows = op.get("rows") or []
        at = int(op["before"])
        insert_rows(self.wb, ws, at, rows, copy_style, coerce)
        self.log.append(f"Inserted {len(rows)} row(s) above row {at} of '{ws.title}' (formulas, totals and ranges updated)")

    def _op_delete_rows(self, op):
        ws = self._ws(op.get("sheet"))
        start, count = int(op.get("start", 0)), int(op.get("count", 1))
        if start < 1:
            raise DocumentError("delete_rows needs a 1-based 'start' row.")
        ws.delete_rows(start, count)
        self.log.append(f"Deleted {count} row(s) from '{ws.title}' starting at row {start}")

    def _op_replace_text(self, op):
        sheets = [self._ws(op["sheet"])] if op.get("sheet") else self.wb.worksheets
        find, repl = op.get("find", ""), op.get("replace", "")
        total = 0
        for ws in sheets:
            for row in ws.iter_rows():
                for c in row:
                    if isinstance(c.value, str) and not c.value.startswith("=") and find in c.value:
                        c.value = c.value.replace(find, repl)
                        total += 1
        if total == 0:
            raise DocumentError(f"Text '{find}' was not found in the workbook.")
        self.log.append(f"Replaced '{find}' → '{repl}' in {total} cell(s)")

    def _op_rename_sheet(self, op):
        ws = self._ws(op.get("sheet"))
        old = ws.title
        ws.title = str(op.get("name"))[:31]
        self.log.append(f"Renamed sheet '{old}' to '{ws.title}'")

    def _op_add_sheet(self, op):
        source = self._ws(op.get("like"))
        new = self.wb.copy_worksheet(source)
        new.title = str(op.get("name") or f"{source.title} copy")[:31]
        rows = op.get("rows")
        if rows is not None:
            header = guess_header_row(new) or 1
            first_data = header + (1 if op.get("keep_header", True) else 0)
            fill_rows(new, rows, first_data)
        self.log.append(f"Added sheet '{new.title}' in the style of '{source.title}'")


def fill_rows(ws, rows: List[List[Any]], first_row: int) -> None:
    """Replace everything from `first_row` down with `rows`, styled like the original first data row."""
    proto = {c.column: c for c in ws[first_row]} if first_row <= ws.max_row else {}
    height = ws.row_dimensions[first_row].height
    old_last = last_data_row(ws)
    width = max([len(r) for r in rows] + [ws.max_column])
    for r_off, values in enumerate(rows):
        r = first_row + r_off
        for c in range(1, width + 1):
            dst = ws.cell(row=r, column=c)
            src = proto.get(c) or proto.get(max(proto) if proto else 1)
            if src is not None and src is not dst:
                copy_style(src, dst)
            dst.value = coerce(values[c - 1]) if c - 1 < len(values) else None
        if height:
            ws.row_dimensions[r].height = height
    for r in range(first_row + len(rows), old_last + 1):
        for c in range(1, ws.max_column + 1):
            ws.cell(row=r, column=c).value = None


def apply_xlsx_operations(data: bytes, operations: List[Dict[str, Any]]) -> Tuple[bytes, List[str]]:
    editor = XlsxEditor(data)
    out = editor.apply(operations)
    return out, editor.log
