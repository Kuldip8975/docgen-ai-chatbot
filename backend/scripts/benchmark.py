"""End-to-end scale benchmark through the real API code paths.

    python scripts/benchmark.py --gb 5          # tabular: chunked upload → Parquet → SQL
    python scripts/benchmark.py --text-mb 500   # RAG: text streaming → chunks → vectors

Measures wall time and the process's peak memory (RSS) for each stage and writes
docs/benchmarks.md. Synthetic data is generated with DuckDB (fast, deterministic).
Embeddings use the local hashing model so the numbers measure this pipeline, not an
external API's rate limits.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
BENCH = ROOT / "data" / "bench"


class PeakRSS:
    def __init__(self):
        import psutil

        self.proc = psutil.Process()
        self.peak = 0
        self.stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.stop.is_set():
            self.peak = max(self.peak, self.proc.memory_info().rss)
            time.sleep(0.05)

    def reset(self):
        self.peak = self.proc.memory_info().rss

    @property
    def mb(self) -> int:
        return int(self.peak / 1e6)


def make_csv(path: Path, gb: float) -> int:
    import duckdb

    rows = int(gb * 1e9 / 53.5)  # ~53.5 bytes per generated row
    if path.exists() and abs(path.stat().st_size - gb * 1e9) < 0.15 * gb * 1e9:
        return rows
    print(f"Generating {gb} GB CSV ({rows:,} rows)…", flush=True)
    con = duckdb.connect()
    con.execute("SET preserve_insertion_order=false")
    con.execute(f"""COPY (
        SELECT i AS order_id,
               DATE '2023-01-01' + CAST(hash(i) % 1096 AS INTEGER) AS order_date,
               ['West','East','North','South','Central'][1 + CAST(hash(i * 7) % 5 AS INTEGER)] AS region,
               ['Laptop','Phone','Tablet','Monitor','Headset','Camera','Printer','Router'][1 + CAST(hash(i * 13) % 8 AS INTEGER)] AS product,
               ['Enterprise','SMB','Consumer'][1 + CAST(hash(i * 17) % 3 AS INTEGER)] AS segment,
               1 + CAST(hash(i * 19) % 20 AS INTEGER) AS units,
               round(50 + (hash(i * 23) % 195000) / 100.0, 2) AS unit_price,
               [0, 5, 10, 15][1 + CAST(hash(i * 29) % 4 AS INTEGER)] AS discount_pct
        FROM range({rows}) t(i)) TO '{path.as_posix()}' (HEADER, DELIMITER ',')""")
    con.close()
    return rows


def make_text(path: Path, mb: int) -> None:
    if path.exists() and path.stat().st_size >= mb * 1e6 * 0.95:
        return
    print(f"Generating {mb} MB text…", flush=True)
    para = ("Section {n}. The maintenance schedule for unit {n} requires inspection of the hydraulic system, "
            "replacement of filters every {k} months and a pressure test before restart. Records must be kept "
            "for audit purposes and reviewed by the plant supervisor.\n\n")
    with open(path, "w", encoding="utf-8") as f:
        n = 0
        while f.tell() < mb * 1e6:
            f.write("".join(para.format(n=n + j, k=(n + j) % 12 + 1) for j in range(1000)))
            n += 1000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gb", type=float, default=0)
    ap.add_argument("--text-mb", type=int, default=0)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    BENCH.mkdir(parents=True, exist_ok=True)
    work = BENCH / f"run-{int(time.time())}"
    import shutil

    shutil.rmtree(work, ignore_errors=True)
    os.environ.update({
        "DATABASE_URL": f"sqlite:///{(work / 'bench.db').as_posix()}", "FILE_STORAGE_DIR": str(work / "files"),
        "WORKER_MODE": "off", "AUTH_REQUIRED": "false", "GOOGLE_API_KEY": "", "PINECONE_API_KEY": "",
        "MAX_UPLOAD_MB": "51200",  # the 2 GB default is a product setting; the benchmark goes past it
    })
    work.mkdir(parents=True)
    import psutil
    from fastapi.testclient import TestClient

    from app.core.config import settings
    from app.data.engine import run_query
    from app.jobs import drain
    from app.main import app

    rss = PeakRSS()
    results = {"machine": {"cpu": platform.processor() or platform.machine(), "cores": os.cpu_count(),
                           "ram_gb": round(psutil.virtual_memory().total / 1e9, 1), "os": platform.platform(),
                           "duckdb_memory_limit": settings.duckdb_memory_limit}, "runs": []}

    with TestClient(app) as c:
        sid = c.post("/api/sessions", json={}).json()["id"]

        def upload(path: Path) -> dict:
            size = path.stat().st_size
            r = c.post(f"/api/sessions/{sid}/uploads", json={"filename": path.name, "size": size})
            assert r.status_code == 201, r.text
            start = r.json()
            with open(path, "rb") as f:
                for i in range(start["chunks"]):
                    r = c.put(f"/api/uploads/{start['upload_id']}/chunks/{i}", content=f.read(start["chunk_size"]))
                    assert r.status_code == 200, r.text
            return c.post(f"/api/uploads/{start['upload_id']}/complete").json()

        if args.gb:
            src = BENCH / f"sales_{args.gb:g}gb.csv"
            rows = make_csv(src, args.gb)
            size = src.stat().st_size
            run = {"kind": "tabular", "file": src.name, "size_gb": round(size / 1e9, 2), "rows": rows, "stages": []}
            rss.reset(); t = time.time(); f = upload(src)
            run["stages"].append({"stage": "Chunked upload (8 MB chunks)", "seconds": round(time.time() - t, 1), "peak_rss_mb": rss.mb,
                                  "throughput": f"{size / 1e6 / (time.time() - t):.0f} MB/s"})
            rss.reset(); t = time.time(); drain()
            info = next(x for x in c.get(f"/api/sessions/{sid}/files").json() if x["id"] == f["id"])
            assert info["status"] == "ready", info
            parquet = next((work / "files" / "datasets" / f["id"]).glob("*.parquet"))
            run["stages"].append({"stage": "Ingest: CSV → Parquet + profile (DuckDB)", "seconds": round(time.time() - t, 1), "peak_rss_mb": rss.mb,
                                  "throughput": f"{size / 1e6 / (time.time() - t):.0f} MB/s"})
            run["rows_loaded"] = info["datasets"][0]["rows"]
            run["parquet_gb"] = round(parquet.stat().st_size / 1e9, 2)
            table = {info["datasets"][0]["table"]: parquet}
            name = info["datasets"][0]["table"]
            queries = {
                "Total revenue (full scan)": f'SELECT round(sum(units * unit_price * (1 - discount_pct / 100.0)), 2) FROM "{name}"',
                "Revenue by region & year": f'SELECT region, year(order_date) y, round(sum(units * unit_price), 2) FROM "{name}" GROUP BY ALL ORDER BY 1, 2',
                "Top 5 products by units (Enterprise)": f'SELECT product, sum(units) u FROM "{name}" WHERE segment = \'Enterprise\' GROUP BY 1 ORDER BY 2 DESC LIMIT 5',
                "Monthly trend for Laptops": f'SELECT date_trunc(\'month\', order_date) m, count(*) FROM "{name}" WHERE product = \'Laptop\' GROUP BY 1 ORDER BY 1',
                "Distinct customers proxy (approx)": f'SELECT approx_count_distinct(order_id % 10000000) FROM "{name}"',
            }
            run["queries"] = []
            for label, sql in queries.items():
                rss.reset(); t = time.time(); r = run_query(table, sql)
                run["queries"].append({"query": label, "ms": int((time.time() - t) * 1000), "rows": len(r.rows), "peak_rss_mb": rss.mb})
            results["runs"].append(run)
            print(json.dumps(run, indent=2))

        if args.text_mb:
            src = BENCH / f"manual_{args.text_mb}mb.txt"
            make_text(src, args.text_mb)
            size = src.stat().st_size
            run = {"kind": "rag-text", "file": src.name, "size_mb": round(size / 1e6), "stages": []}
            rss.reset(); t = time.time(); f = upload(src)
            run["stages"].append({"stage": "Chunked upload", "seconds": round(time.time() - t, 1), "peak_rss_mb": rss.mb})
            rss.reset(); t = time.time(); drain()
            info = next(x for x in c.get(f"/api/sessions/{sid}/files").json() if x["id"] == f["id"])
            assert info["status"] == "ready", info
            secs = time.time() - t
            run["stages"].append({"stage": "Stream → chunk → embed (local) → vector store", "seconds": round(secs, 1), "peak_rss_mb": rss.mb,
                                  "throughput": f"{info['indexed_chunks'] / secs:.0f} chunks/s"})
            run["chunks"] = info["indexed_chunks"]
            from app.rag.retrieval import retrieve

            t = time.time(); hits = retrieve(sid, "hydraulic pressure test before restart for unit 4242", k=5, min_score=0)
            run["retrieval_ms"] = int((time.time() - t) * 1000)
            run["top_hit"] = hits[0]["text"][:120] if hits else None
            results["runs"].append(run)
            print(json.dumps(run, indent=2))

    rss.stop.set()
    write_report(results)
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)


def write_report(results: dict) -> None:
    out = ROOT.parent / "docs" / "benchmarks.md"
    out.parent.mkdir(exist_ok=True)
    m = results["machine"]
    lines = ["# Scale benchmarks", "",
             f"Machine: {m['cores']} logical cores, {m['ram_gb']} GB RAM, {m['os']}. DuckDB memory limit: {m['duckdb_memory_limit']}.",
             f"Reproduce with `python scripts/benchmark.py {' '.join(sys.argv[1:])}` from `backend/`.", ""]
    for run in results["runs"]:
        if run["kind"] == "tabular":
            lines += [f"## Tabular: {run['size_gb']} GB CSV, {run['rows_loaded']:,} rows → {run['parquet_gb']} GB Parquet", "",
                      "| Stage | Time | Throughput | Peak RAM (process) |", "|---|---|---|---|"]
            lines += [f"| {s['stage']} | {s['seconds']} s | {s.get('throughput', '')} | {s['peak_rss_mb']} MB |" for s in run["stages"]]
            lines += ["", "| SQL query (full table) | Time | Peak RAM |", "|---|---|---|"]
            lines += [f"| {q['query']} | {q['ms']:,} ms | {q['peak_rss_mb']} MB |" for q in run["queries"]]
        else:
            lines += [f"## RAG: {run['size_mb']} MB text → {run['chunks']:,} chunks", "",
                      "| Stage | Time | Throughput | Peak RAM (process) |", "|---|---|---|---|"]
            lines += [f"| {s['stage']} | {s['seconds']} s | {s.get('throughput', '')} | {s['peak_rss_mb']} MB |" for s in run["stages"]]
            lines += ["", f"Semantic search over all chunks: {run['retrieval_ms']} ms."]
        lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")
    (out.parent / "benchmarks.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nReport written to {out}")


if __name__ == "__main__":
    main()
