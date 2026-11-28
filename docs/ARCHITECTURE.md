# Architecture & design

This document explains how DocGen AI works inside: the agent workflow, the document engine that keeps layouts
intact, the retrieval pipeline, background processing, and the security model. The README has the overview
and setup.

## 1. Components

| Component | Code | Responsibility |
|---|---|---|
| Web app | `frontend/src` | Sign-in, chat list, streaming chat UI with agent trace, source chips, file cards, files panel, light/dark theme |
| Edge proxy | `frontend/functions/api/[[path]].js` | Cloudflare Pages Function: forwards `/api/*` to the backend with a shared secret and the visitor IP |
| API | `backend/app/api.py`, `main.py` | Auth, sessions, uploads (multipart + chunked), downloads, SSE chat endpoint, security headers |
| Orchestration | `backend/app/services.py` | One chat turn: loads context, runs the graph, persists messages, files and versions, indexes outputs |
| Agents | `backend/app/agents/` | LangGraph state graph of 10 nodes (`graph.py`, `nodes.py`, `prompts.py`, `state.py`) |
| Document engine | `backend/app/documents/` | Analyzers, editors, generators, themes/logos/figures, validator, PDF conversion and page layout |
| Retrieval | `backend/app/rag/` | Text streaming & chunking, Gemini embeddings, Pinecone / local vector store, search |
| Data | `backend/app/data/engine.py` | DuckDB over Parquet with read-only SQL, memory and time limits |
| Jobs | `backend/app/jobs.py`, `worker.py`, `ingest.py` | Durable job queue in Postgres; ingestion workers (embedded or separate processes) |
| Storage | `backend/app/storage.py` | Opaque-key file store with streaming writes and atomic moves |

## 2. A chat turn, step by step

1. `POST /api/sessions/{id}/messages` with the text and attachment ids (filtered to files of that chat).
2. `services.run_turn` builds the `AgentState`: recent history, the chat's files (with lineage and versions),
   attachments, queryable tables.
3. The LangGraph workflow runs; each node returns a partial state update and a trace step that is streamed to
   the browser as an SSE event (`step`), so the user sees *Supervisor → Analyst → Researcher → …* live.
4. Generated files are saved as **new versions** (`parent_id`, `version`), validated, and indexed for RAG.
5. The assistant message is stored with its trace, sources, artifacts and validation report (`meta`), then the
   final `message` and `done` events close the stream.

## 3. The agent graph

```
START → Supervisor ─┬─ edit/generate/analyze → Analyst ─┬─ analyze → Responder
                    │                                    └─ edit/generate → Researcher
                    ├─ answer/research/data/summarize/chat → Researcher
                    ├─ convert → Converter → Responder
                    └─ clarify/error → Responder
Researcher → Data Analyst ─┬─ edit/generate → Planner → Builder → Validator ─┬─ ok → Responder
                           │                                ▲               └─ issues (≤ 2 retries) ┘
                           └─ questions → Writer → Responder
```

### Supervisor: model + deterministic guards

The routing model (`gpt-oss-20b`, structured output `RouteDecision`) decides intent, target file, sources,
output format, variants, logos/images and search query. Small models make predictable mistakes, so the
supervisor applies **deterministic guards** after the model:

| Guard | Why |
|---|---|
| "write/create/make … report/deck/sheet" → `generate` | the model sometimes answers in chat instead of producing a file |
| PDF text-edit requests → honest clarify with 4 real options | PDF text cannot be edited in place; never return an identical copy as a fake edit |
| "PDF report" without a PDF source → generate DOCX + export PDF | keeps the editable source and the PDF |
| restyle / "add images" on a deck we generated → re-generate from the same sources | an edit cannot change a theme; keeps the previous theme for image-only requests |
| factual question, no files, model asked to clarify → web research | users should not be asked to supply the answer |
| question with uploaded files but model asked to clarify → answer with retrieval | file names do not show contents |
| page-layout options only when explicitly asked | models like to fill optional fields |

### Planner ↔ Validator loop

The Planner emits JSON operations (edit) or blocks/slides/sheets (generate). The Builder applies them; invalid
operations are reported back. The Validator scores layout fidelity and, if the score is below threshold or
operations failed, sends the issues back to the Planner (max 2 revisions). Edits that change nothing are
reported as "no change" instead of producing an identical v2.

## 4. Document engine

### Analysis (`documents/analyzer/`)
- **DOCX:** sections (page size, orientation, margins), headers/footers, styles in use with fonts/sizes/colours,
  numbering, tables, images and their anchors, an outline with stable ids (`p0…`, `t0.r1.c2`).
- **PPTX:** slide size, masters and layouts with placeholders, theme fonts/colours, per-slide shapes with ids
  (`s2.sh3`), pictures (logos), charts, tables, groups, notes.
- **XLSX:** sheets, used ranges, header rows, column widths, number formats, fonts/fills/borders, merged cells,
  formulas, charts, data validation, defined names, conditional formatting.
- **PDF:** pages, sizes, text per page, images; logos and figures (with "Figure N:" captions) are extracted for
  decks.

### Editing (`documents/editor/`)
- Operations reference the original ids, so the plan cannot drift.
- Text replacement works across runs (`text_runs.py`) and keeps the first run's formatting.
- New paragraphs/bullets/rows/slides are **cloned from an existing element** ("like": `p5`, slide 2), so they
  inherit numbering, styles and layout.
- `xlsx_insert.insert_rows` inserts rows like Excel does: it shifts formulas (ranges ending right above the
  insert point grow, so `SUM(C4:C6)` becomes `SUM(C4:C7)`), merged cells, conditional formatting, data
  validation, tables, defined names, chart anchors and series references, and row heights; empty cells of new
  rows inherit the formulas of the row above.

### Generation (`documents/generator/`)
- DOCX: blocks (title, headings, paragraphs, bullets, numbered, tables, page breaks) rendered with the
  template's own styles; template body removed, headers/footers/logos kept.
- PPTX: slides placed on the template's matching layouts (title, section, content, table, closing); text is
  fitted to placeholders; unused template slides pruned.
- XLSX: sheets copied from the template's design (header style, column formats), real numbers and formulas.
- **Themes** (`themes.py`): five built-in prototype decks built in memory and cached; the theme name is stored
  in the deck's core properties so later requests can keep or change it. Logos from the source document are
  placed on white cards; figures go on the slides the planner chose (`"image": "F2"`), with captions.

### Validation (`documents/validator.py`)
Compares template and output analyses: page setup and margins, fonts and styles, slide size, masters and
layouts, sheet formats, logos/pictures, headers/footers. Returns a score, pass/fail and human-readable checks;
the Responder shows it as "Layout preserved: 100%".

### PDF (`documents/convert.py`, `pdf_layout.py`)
Office files are rendered by LibreOffice (Linux/Docker) or MS Office (Windows) for exact output; the page count
is checked. Page size, orientation and N-up (2/4 slides per page) are applied by re-composing PDF pages.

## 5. Retrieval-augmented generation

1. **Ingestion job** per upload: text is streamed page by page (PDF/DOCX/PPTX/TXT/MD), split with
   LangChain's recursive splitter (1000 chars, 150 overlap), embedded with Gemini (768-d) in batches with
   retry/back-off, and upserted to Pinecone under the chat session's own namespace with `file_id`, page and chunk metadata.
2. **Search** at question time embeds the query, searches only that chat's namespace (optionally filtered by file ids); interactive searches fail
   fast (2 attempts, ≤ 5 s waits) so a rate-limited embedding API never blocks the chat.
3. **Whole-document questions** ("summarise this report") use a long-context model over the full text
   (cached per file) instead of top-k chunks.
4. Results from web, documents and SQL share one numbering (`S1…`) for citations.

## 6. Big data

CSV/Excel/JSON/Parquet uploads are converted to zstd Parquet by DuckDB (memory-capped, spills to disk) and
profiled (columns, types, sample values). The Data Analyst writes `SELECT`/`WITH` queries only; the engine
blocks file functions and DDL/DML and enforces a timeout and row limit. Results are sources the writer must
quote exactly. Benchmarks: [benchmarks.md](benchmarks.md).

## 7. Background jobs

Jobs live in Postgres (`jobs` table) and are claimed with `SELECT … FOR UPDATE SKIP LOCKED`, leased for a
fixed time and retried with back-off (max attempts). Workers run inside the API process (`WORKER_MODE=embedded`)
or as separate processes (`python -m app.worker`, scale with `docker compose up --scale worker=N`). Upload
progress is shown in the UI by polling.

## 8. Security model

- **Identity:** bcrypt hashes; JWT (HS256) in an HttpOnly, Secure, SameSite=Lax cookie; login always runs a
  bcrypt comparison (timing-equalised); per-IP auth rate limits and per-user API rate limits; Google sign-in
  verifies the ID token's audience, issuer and verified email.
- **Authorization:** every lookup of sessions, files and messages is scoped to the current user; attachments
  are filtered to the chat's own files at the service layer as well (defence in depth).
- **File safety:** opaque storage keys, OOXML package checks (zip-bomb ratio, entry count, macro-enabled types),
  rejection of external relationships (`file:`, UNC, remote images/OLE/templates → SSRF/LFI), `defusedxml`.
- **LLM safety:** the data agent can only read; prompts forbid invented facts and contact details; uploaded
  content is treated as data.
- **Transport/edge:** CSP, HSTS, frame denial, nosniff, Referrer-Policy, Permissions-Policy; in production the
  backend only answers requests carrying the proxy secret, so the Cloudflare edge is the single entry point.
- **Secrets:** environment variables only (`.env` git-ignored; Render/Cloudflare secret stores in production).

## 9. Design decisions & trade-offs

| Decision | Reason |
|---|---|
| Operations on original ids instead of regenerating files | the only reliable way to keep complex layouts (masters, numbering, charts) intact |
| Structured output + deterministic guards around a small routing model | fast and cheap routing, with predictable behaviour on known failure modes |
| Validator-driven retry loop | catches broken plans automatically instead of relying on the model being right first time |
| One source numbering across web, RAG and SQL | uniform, traceable citations in chat and in documents |
| Postgres job queue instead of a broker | one less service; `SKIP LOCKED` gives safe concurrent workers |
| Cloudflare proxy in front of the API | first-party cookies without CORS, edge caching for the app, backend not directly reachable |
| Honest refusals (PDF text edits, unknown columns) | a fake success is worse than a clear limitation for an enterprise tool |
