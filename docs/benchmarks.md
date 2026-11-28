# Scale benchmarks

Machine: 4 logical cores, 12.8 GB RAM, Windows-10-10.0.19045-SP0. DuckDB memory limit: 1GB.
Reproduce with `python scripts/benchmark.py --gb 5 --text-mb 200` from `backend/`. All stages go through the real API code (chunked upload endpoints, job queue, ingestion worker).

## Tabular: 5.01 GB CSV, 93,457,943 rows → 0.72 GB Parquet

| Stage | Time | Throughput | Peak RAM (process) |
|---|---|---|---|
| Chunked upload (8 MB chunks) | 319.4 s | 16 MB/s | 584 MB |
| Ingest: CSV → Parquet + profile (DuckDB) | 322.8 s | 16 MB/s | 547 MB |

| SQL query (full table) | Time | Peak RAM |
|---|---|---|
| Total revenue (full scan) | 3,556 ms | 400 MB |
| Revenue by region & year | 10,441 ms | 419 MB |
| Top 5 products by units (Enterprise) | 3,417 ms | 417 MB |
| Monthly trend for Laptops | 2,703 ms | 382 MB |
| Distinct customers proxy (approx) | 4,515 ms | 387 MB |

## RAG: 200 MB text → 259,659 chunks

| Stage | Time | Throughput | Peak RAM (process) |
|---|---|---|---|
| Chunked upload | 10.0 s |  | 501 MB |
| Stream → chunk → embed (local) → vector store | 1253.8 s | 207 chunks/s | 517 MB |

Semantic search over all chunks: 5,778 ms in this run → **1,080 ms** after the optimisation found by this benchmark
(vectors stored unit-normalised, whole-namespace search streams the memory-mapped file instead of gathering rows;
re-measured on 260,000 × 768-d vectors, deleted chunks still excluded).

## What the numbers show

- **Memory stays flat as data grows.** 93 million rows (5 GB) were ingested with a ~0.6 GB peak process footprint on a
  12 GB laptop: uploads are streamed in 8 MB chunks, CSV is converted by DuckDB with a 1 GB memory cap and spill-to-disk,
  and Excel is read row by row. File size is bounded by disk, not RAM.
- **Columnar storage pays off.** 5 GB of CSV became 0.72 GB of zstd Parquet (7x smaller), and full scans over all
  93M rows answer analytical questions in 3-10 s on 4 cores; the agent never pulls raw rows into the LLM.
- **Bottlenecks found and fixed:** DuckDB row-by-row inserts for vectors were ~10,000x too slow (132 s per 64 chunks)
  and were replaced by an append-only memory-mapped store; local vector search went from 5.8 s to 1.1 s.
- **Where production differs:** text indexing here uses the offline hashing embedder (~200-500 chunks/s, CPU bound).
  With Gemini embeddings the limit is the API quota, so throughput scales with more worker processes
  (`docker compose up --scale worker=N`, jobs are claimed with `FOR UPDATE SKIP LOCKED`), and Pinecone serves
  approximate nearest-neighbour search in milliseconds instead of a brute-force scan.
