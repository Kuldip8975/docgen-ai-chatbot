"""Big-data engine on DuckDB.

Ingestion converts CSV/TSV/JSON/JSONL/Parquet/XLSX into zstd-compressed Parquet
with streaming, out-of-core operators (memory is capped and DuckDB spills to a temp
directory), so files far larger than RAM can be loaded on a laptop. Excel is read
row by row with openpyxl's read-only mode, never fully in memory.

Queries run on a fresh in-memory DuckDB connection per request with views over
the session's Parquet files. Safety: only a single SELECT/WITH statement is allowed,
dangerous functions/keywords are rejected, external file access is restricted to
the dataset directory, a row cap applies and long queries are interrupted.
"""
from __future__ import annotations

import csv
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import duckdb

from app.core.config import settings

logger = logging.getLogger(__name__)

TABULAR_TYPES = {"csv", "tsv", "json", "jsonl", "parquet", "xlsx"}


class QueryError(ValueError):
    pass


def _connect(temp_dir: Optional[Path] = None) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute(f"SET memory_limit='{settings.duckdb_memory_limit}'")
    con.execute(f"SET threads={max(1, settings.duckdb_threads)}")
    con.execute("SET preserve_insertion_order=false")  # lets big COPYs stream with less memory
    tmp = temp_dir or (Path(settings.file_storage_dir) / "tmp" / "duckdb")
    tmp.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET temp_directory='{tmp.as_posix()}'")
    return con


def _sql_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def table_name_for(filename: str, sheet: Optional[str] = None, taken: Iterable[str] = ()) -> str:
    base = re.sub(r"\.[A-Za-z0-9]+$", "", filename)
    if sheet:
        base = f"{base}_{sheet}"
    name = re.sub(r"[^a-z0-9]+", "_", base.lower()).strip("_") or "data"
    if name[0].isdigit():
        name = f"t_{name}"
    name = name[:50]
    candidate, i = name, 2
    taken = set(taken)
    while candidate in taken:
        candidate = f"{name}_{i}"
        i += 1
    return candidate


@dataclass
class TableInfo:
    sheet: Optional[str]
    parquet: Path
    row_count: int = 0
    columns: List[Dict[str, Any]] = field(default_factory=list)
    sample: List[List[Any]] = field(default_factory=list)


def _xlsx_sheets_to_csv(path: Path, out_dir: Path, progress=None) -> List[tuple]:
    """Stream every non-empty sheet into a CSV (header = first non-empty row)."""
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    results = []
    try:
        sheets = wb.worksheets
        for s_i, ws in enumerate(sheets):
            target = out_dir / f"sheet_{s_i}.csv"
            rows = 0
            header_seen = False
            with open(target, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                for row in ws.iter_rows(values_only=True):
                    if not header_seen:
                        if sum(v is not None and str(v).strip() != "" for v in row) < 2:
                            continue  # skip title rows above the header
                        header_seen = True
                    writer.writerow(["" if v is None else v for v in row])
                    rows += 1
                    if progress and rows % 50000 == 0:
                        progress(f"Reading sheet '{ws.title}': {rows:,} rows")
            if rows > 1:
                results.append((ws.title, target))
            else:
                target.unlink(missing_ok=True)
    finally:
        wb.close()
    return results


def _profile(con, parquet: Path, max_cols: int = 60) -> TableInfo:
    src = f"read_parquet({_sql_str(parquet.as_posix())})"
    info = TableInfo(sheet=None, parquet=parquet)
    info.row_count = con.execute(f"SELECT count(*) FROM {src}").fetchone()[0]
    cols = con.execute(f"DESCRIBE SELECT * FROM {src}").fetchall()
    info.columns = [{"name": c[0], "type": c[1]} for c in cols]
    if len(cols) <= max_cols:
        try:
            stats = con.execute(f"SUMMARIZE SELECT * FROM {src}").fetchall()
            by_name = {s[0]: s for s in stats}
            for c in info.columns:
                s = by_name.get(c["name"])
                if s:  # column_name, column_type, min, max, approx_unique, avg, std, q25, q50, q75, count, null_percentage
                    c.update({"min": _short(s[2]), "max": _short(s[3]), "distinct": s[4], "null_pct": float(s[11]) if s[11] is not None else None})
        except duckdb.Error as exc:  # stats are nice-to-have
            logger.info("SUMMARIZE failed: %s", exc)
    info.sample = [[_jsonable(v) for v in r] for r in con.execute(f"SELECT * FROM {src} LIMIT 5").fetchall()]
    return info


def _short(v):
    s = None if v is None else str(v)
    return s if s is None or len(s) <= 60 else s[:57] + "…"


def _jsonable(v):
    if v is None or isinstance(v, (int, float, str, bool)):
        return v
    return str(v)


def convert_to_parquet(path: Path, ext: str, out_dir: Path, progress=None) -> List[TableInfo]:
    """Convert a tabular file into one Parquet file per table. Streams; RAM stays bounded."""
    out_dir.mkdir(parents=True, exist_ok=True)
    work = out_dir / "_work"
    work.mkdir(exist_ok=True)
    con = _connect(work / "spill")
    tables: List[TableInfo] = []
    try:
        sources: List[tuple] = []
        p = _sql_str(path.as_posix())
        if ext in ("csv", "tsv"):
            sep = ", delim='\\t'" if ext == "tsv" else ""
            sources.append((None, f"read_csv({p}, header=true, sample_size=100000, ignore_errors=true, null_padding=true{sep})"))
        elif ext in ("json", "jsonl"):
            fmt = ", format='newline_delimited'" if ext == "jsonl" else ""
            sources.append((None, f"read_json_auto({p}{fmt}, maximum_object_size=67108864)"))
        elif ext == "parquet":
            sources.append((None, f"read_parquet({p})"))
        elif ext == "xlsx":
            for sheet, csv_path in _xlsx_sheets_to_csv(path, work, progress):
                sources.append((sheet, f"read_csv({_sql_str(csv_path.as_posix())}, header=true, sample_size=100000, ignore_errors=true, null_padding=true)"))
        else:
            raise QueryError(f"Unsupported data file type: {ext}")

        for i, (sheet, src) in enumerate(sources):
            target = out_dir / f"table_{i}.parquet"
            if progress:
                progress(f"Converting {'sheet ' + repr(sheet) if sheet else 'data'} to Parquet")
            t0 = time.time()
            con.execute(f"COPY (SELECT * FROM {src}) TO {_sql_str(target.as_posix())} (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 122880)")
            info = _profile(con, target)
            info.sheet = sheet
            logger.info("Converted %s%s: %s rows in %.1fs", path.name, f"[{sheet}]" if sheet else "", f"{info.row_count:,}", time.time() - t0)
            tables.append(info)
    except duckdb.Error as exc:
        raise QueryError(f"Could not read the data file: {str(exc).splitlines()[0][:300]}") from exc
    finally:
        con.close()
        for f in work.glob("*"):
            if f.is_file():
                f.unlink(missing_ok=True)
        import shutil

        shutil.rmtree(work, ignore_errors=True)
    return tables


# ── querying ──────────────────────────────────────────────────────────────

_FORBIDDEN = re.compile(
    r"\b(attach|detach|copy|export|import|install|load|pragma|set|reset|call|create|insert|update|delete|drop|alter|"
    r"truncate|vacuum|checkpoint|read_csv\w*|read_json\w*|read_parquet|read_text|read_blob|parquet_scan|"
    r"glob|httpfs|getenv|query_table|sniff_csv)\b",
    re.I,
)


def validate_sql(sql: str) -> str:
    s = (sql or "").strip().rstrip(";").strip()
    s_nocomment = re.sub(r"--[^\n]*|/\*.*?\*/", " ", s, flags=re.S)
    if not re.match(r"^\s*(select|with)\b", s_nocomment, re.I):
        raise QueryError("Only SELECT queries are allowed.")
    if ";" in s_nocomment:
        raise QueryError("Only one statement is allowed.")
    bad = _FORBIDDEN.search(re.sub(r"'(?:[^']|'')*'", "''", s_nocomment))
    if bad:
        raise QueryError(f"'{bad.group(0)}' is not allowed in queries.")
    return s


@dataclass
class QueryResult:
    columns: List[str]
    rows: List[List[Any]]
    truncated: bool
    elapsed_ms: int


def run_query(tables: Dict[str, Path], sql: str, max_rows: Optional[int] = None, timeout: Optional[int] = None) -> QueryResult:
    """Run a read-only query over named Parquet tables."""
    sql = validate_sql(sql)
    max_rows = max_rows or settings.query_max_rows
    con = _connect()
    try:
        for name, path in tables.items():
            con.execute(f'CREATE VIEW "{name}" AS SELECT * FROM read_parquet({_sql_str(path.as_posix())})')
        # after the views exist, lock the connection down
        dirs = sorted({p.parent.as_posix() for p in tables.values()})
        try:
            con.execute(f"SET allowed_directories=[{', '.join(_sql_str(d + '/') for d in dirs)}]")
            con.execute("SET enable_external_access=false")
            con.execute("SET lock_configuration=true")
        except duckdb.Error as exc:  # older DuckDB: the SQL validator still applies
            logger.info("DuckDB sandbox settings unavailable: %s", exc)

        timer = threading.Timer(timeout or settings.query_timeout_seconds, con.interrupt)
        timer.start()
        t0 = time.time()
        try:
            cur = con.execute(f"SELECT * FROM ({sql}) AS q LIMIT {max_rows + 1}")
            rows = cur.fetchall()
            cols = [d[0] for d in cur.description]
        except duckdb.InterruptException as exc:
            raise QueryError(f"The query took longer than {timeout or settings.query_timeout_seconds}s and was stopped.") from exc
        except duckdb.Error as exc:
            raise QueryError(str(exc).splitlines()[0][:400]) from exc
        finally:
            timer.cancel()
        return QueryResult(columns=cols, rows=[[_jsonable(v) for v in r] for r in rows[:max_rows]],
                           truncated=len(rows) > max_rows, elapsed_ms=int((time.time() - t0) * 1000))
    finally:
        con.close()


def export_query(tables: Dict[str, Path], sql: str, target: Path, fmt: str) -> int:
    """Write the full result of a read-only query to CSV/Parquet (streamed). Returns rows written."""
    sql = validate_sql(sql)
    con = _connect()
    try:
        for name, path in tables.items():
            con.execute(f'CREATE VIEW "{name}" AS SELECT * FROM read_parquet({_sql_str(path.as_posix())})')
        options = "FORMAT parquet, COMPRESSION zstd" if fmt == "parquet" else "FORMAT csv, HEADER true"
        con.execute(f"COPY ({sql}) TO {_sql_str(target.as_posix())} ({options})")
        return con.execute(f"SELECT count(*) FROM ({sql}) q").fetchone()[0]
    except duckdb.Error as exc:
        raise QueryError(str(exc).splitlines()[0][:400]) from exc
    finally:
        con.close()
