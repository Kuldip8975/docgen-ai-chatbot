# DocGen AI — Multi-Agent Chatbot for Document Analysis, Editing & Generation

**Live app:** https://docgen-ai-d5i.pages.dev &nbsp;·&nbsp; **Demo video (4 min):** https://github.com/Kuldip8975/docgen-ai-chatbot/blob/main/frontend/public/demo.mp4
(also the **View demo** button on the sign-in page)

DocGen AI is a session-based chatbot where a team of LangGraph agents **analyses the layout of Word, PowerPoint
and Excel templates, edits them in conversation without breaking their design, and generates new documents in
the same design** — with web research, retrieval over uploaded files (RAG) and a citation on every sourced fact.

> NextAstra assignment: *AI Chatbot & Document Generation Platform* — Python · FastAPI · React · LangGraph ·
> LangChain · Pinecone · PostgreSQL.

---

## Contents

1. [What it does](#what-it-does)
2. [Architecture](#architecture)
3. [The agents](#the-agents)
4. [Tech stack](#tech-stack)
5. [Run it locally](#run-it-locally)
6. [How to use it](#how-to-use-it)
7. [Sample templates and outputs](#sample-templates-and-outputs)
8. [Layout preservation & validation](#layout-preservation--validation)
9. [Citations and traceability](#citations-and-traceability)
10. [Security](#security)
11. [Scale & performance](#scale--performance)
12. [Tests](#tests)
13. [Deployment](#deployment)
14. [Project structure](#project-structure)
15. [API reference](#api-reference)
16. [Limitations & honest notes](#limitations--honest-notes)

---

## What it does

| Capability | Details |
|---|---|
| **Template analysis** | Page/slide size, margins, headers/footers, logos and their positions, fonts, colours, styles, tables, slide masters & layouts, Excel formats, merged cells, formulas, charts. Ask *"Analyze this template's layout"*. |
| **Conversational editing** | *"Change Q2 to Q3 and add two bullets after the highlights"* → a new version of the file (v1 → v2 → v3…), only the requested parts change. Works on DOCX, PPTX, XLSX. |
| **Generation in a template's design** | *"Using this deck's design, make a 6-slide deck about our 2027 hiring plan"* → new content poured into the template's masters, styles and logos. |
| **Stylish decks without a template** | Five built-in themes (Midnight Gold, Ocean Blue, Emerald Modern, Sunset Coral, Royal Purple), up to 3 designs at once (*"give me 2 PPTs"*), the logo from the user's source PDF/DOCX and, on request, its figures with captions. |
| **Web research + RAG** | Tavily web search and Pinecone vector search over uploaded PDF/DOCX/PPTX/TXT/MD, merged into one numbered source list. |
| **Citations** | Every sourced sentence carries `[S1]`-style markers, shown as clickable chips; generated documents get a *Sources* section. |
| **Data questions over big files** | CSV/Excel/JSON/Parquet up to several GB are converted to Parquet and queried with DuckDB SQL written by an agent (exact numbers, never guessed). |
| **PDF export** | DOCX/PPTX/XLSX → PDF through an office engine (LibreOffice on Linux, MS Office on Windows); page size, orientation and N-up handouts on request. |
| **Validation on every output** | A layout report compares the output with its template (fonts, margins, masters, styles, formats…) and scores it; failures trigger an automatic re-plan. |
| **Honest answers** | It never fakes an edit: PDFs cannot be edited in place, so it says so and offers real options; unknown spreadsheet columns are reported, not invented. |

---

## Architecture

```mermaid
flowchart LR
    U[Browser<br/>React + Vite] -->|HTTPS| CF[Cloudflare Pages<br/>static app + /api proxy function]
    CF -->|/api/* + proxy secret| API[FastAPI<br/>auth · sessions · uploads · SSE chat]
    API --> G[LangGraph<br/>10-agent workflow]
    G --> LLM[Groq<br/>gpt-oss-120b / 20b]
    G --> WEB[Tavily<br/>web search]
    G --> VDB[(Pinecone<br/>vectors)]
    G --> DOC[Document engine<br/>python-docx · python-pptx · openpyxl]
    API --> PG[(PostgreSQL<br/>users · chats · files · jobs)]
    API --> Q[Job queue + workers<br/>ingest · chunk · embed]
    Q --> EMB[Gemini embeddings]
    Q --> VDB
    Q --> DUCK[DuckDB + Parquet<br/>big tabular data]
    DOC --> LO[LibreOffice<br/>PDF export]
```

**Request flow of one chat turn:** the browser posts a message → FastAPI runs the LangGraph workflow and
streams every agent step to the UI over Server-Sent Events → generated files are stored as new versions
linked to their parent file, validated, indexed for RAG and offered for download.

### The workflow graph

```mermaid
flowchart TD
    S([Supervisor]) -->|edit / generate / analyze| A[Document Analyst]
    S -->|answer / research / data / summarize / chat| R[Researcher]
    S -->|convert| C[Converter]
    S -->|clarify| RE
    A -->|analyze| RE([Responder])
    A -->|edit / generate| R
    R --> D[Data Analyst]
    D -->|edit / generate| P[Planner]
    D -->|questions| W[Writer]
    P --> B[Builder]
    B --> V[Validator]
    V -->|issues found, retry ≤ 2| P
    V -->|passed| RE
    W --> RE
    C --> RE
```

---

## The agents

| Agent | Job |
|---|---|
| **Supervisor** | Classifies the turn (edit, generate, analyze, convert, answer, research, data, summarize, chat, clarify), picks the target file and sources. Deterministic guards correct common model mistakes (e.g. "write a brief" must create a file, PDF text edits get an honest answer, factual questions without files go to the web). |
| **Document Analyst** | Extracts the template's structure and design (fonts, margins, masters, styles, logos, Excel formats) and, for decks without a template, picks built-in themes. |
| **Researcher** | Runs web search (Tavily, with timeouts and a DuckDuckGo fallback) and vector retrieval (Pinecone) and numbers the sources `S1…Sn`. |
| **Data Analyst** | Writes read-only DuckDB SQL over the user's Parquet tables; results become citable sources. |
| **Planner** | Turns the request into structured operations (edit) or content blocks/slides/sheets (generate), with source markers. |
| **Builder** | Applies the plan with python-docx / python-pptx / openpyxl, cloning existing formatting so the design is preserved; places logos and figures. |
| **Validator** | Compares the output with the template and scores layout fidelity; sends the plan back with feedback if something broke. |
| **Converter** | Exports to PDF and re-lays out PDF pages (A4/Letter, landscape, 2/4 slides per page). |
| **Writer** | Writes cited answers from the numbered sources. |
| **Responder** | Composes the final reply: what changed, the validation summary, citations and download links. |

---

## Tech stack

| Layer | Technology |
|---|---|
| Frontend | React 18, TypeScript, Vite, react-markdown; deployed on Cloudflare Pages (+ a Pages Function proxy) |
| API | FastAPI, Pydantic, SSE streaming, JWT in an HttpOnly cookie, Google Sign-In (optional) |
| Agents | LangGraph (state graph, conditional edges, retry loop), LangChain (`ChatGroq`, structured output) |
| LLM | Groq — `openai/gpt-oss-120b` (writing/planning) and `openai/gpt-oss-20b` (routing) |
| Embeddings | Google Gemini `gemini-embedding-001` (768-d) |
| Vector DB | Pinecone serverless (local on-disk store when no key) |
| Web search | Tavily (DuckDuckGo fallback) |
| Database | PostgreSQL (Supabase) via SQLAlchemy + Alembic (SQLite for local dev/tests) |
| Documents | python-docx, python-pptx, openpyxl, pypdf, LibreOffice (PDF) |
| Big data | DuckDB + Parquet, chunked uploads, background job queue (`FOR UPDATE SKIP LOCKED`) |
| Hosting | Cloudflare Pages (frontend) · Render (backend Docker) · Supabase (Postgres) · Pinecone |

---

## Run it locally

### Prerequisites

- Python **3.11**, Node.js **20+** (22 recommended)
- Free API keys: [Groq](https://console.groq.com/keys), [Google AI Studio](https://aistudio.google.com/apikey)
  (embeddings), [Pinecone](https://app.pinecone.io), [Tavily](https://app.tavily.com)
  — every key is optional: without them the app falls back to local embeddings, a local vector store,
  DuckDuckGo and SQLite (an LLM key is needed for chat).
- Optional: LibreOffice (or MS Office on Windows) for PDF export.

### 1. Backend

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then fill in the keys (see the comments in the file)
uvicorn app.main:app --port 8000
```

`DATABASE_URL` empty = SQLite in `backend/data/`. For Supabase run `python scripts/set_database_url.py`
(it URL-encodes the password and tests the connection). Tables are created/migrated on start (Alembic).

### 2. Frontend

```bash
cd frontend
npm install
npm run dev                   # http://localhost:5173  (proxies /api to :8000)
```

Or build once (`npm run build`) and open **http://localhost:8000** — FastAPI serves the built app.

### 3. Docker (whole stack: Postgres + API + worker)

```bash
cp backend/.env.example backend/.env   # fill in keys
docker compose up --build              # http://localhost:8000
```

---

## How to use it

1. **Sign up** (email + password, or Google if configured) and start a chat.
2. **Attach files** with the paperclip (DOCX, PPTX, XLSX, PDF, TXT, MD, CSV, JSON, Parquet).
3. Ask in plain language. Examples:

| Goal | Try |
|---|---|
| Analyse a template | *"Analyze this template's structure and formatting: fonts, margins, logos, masters."* |
| Edit with layout kept | *"Replace 'Q2 2026' with 'Q3 2026' and add a bullet 'NPS rose to 62' after the highlights."* |
| Follow-up edit | *"Make the title shorter."* → creates v3 of the same file |
| Generate in a design | *"Using this report's design, write a 2-page brief on AI adoption in Indian banks with sources."* |
| Deck from a report | *"Make a stylish presentation from this PDF with its logo and figures. Give me 2 designs."* |
| Excel edit | *"Add department Support owned by Kiran with Q1 60000 and Q2 65000; keep totals correct."* |
| Research | *"What changed in India's DPDP Act rules in 2026? Cite sources."* |
| Data question | *"Top 5 products by revenue in 2025 by region"* (on an uploaded CSV/Excel) |
| PDF | *"Make a PDF of this deck, 2 slides per page, A4."* |

Every reply shows the **agent trace** (which agents ran and what they did), **source chips** for citations and
**download cards** for generated files with their **layout score**. The *Files* panel lists all versions.

---

## Sample templates and outputs

`samples/templates/` holds three templates with a logo; `samples/outputs/` the results of edit/generate runs,
and `samples/outputs/validation_report.json` their layout reports. Regenerate with
`python -m scripts.make_sample_outputs` (from `backend/`).

| Output | From | Layout score |
|---|---|---|
| `edited_company_report.docx` | edit of `company_report_template.docx` | 100% |
| `generated_ai_strategy.docx` | new document in the report's design | 100% |
| `edited_pitch_deck.pptx` | edit of `pitch_deck_template.pptx` | 100% |
| `generated_ai_strategy_deck.pptx` | new deck in the template's design | 100% |
| `generated_ai_strategy_deck_midnight_theme.pptx` / `_ocean_theme.pptx` | same content, built-in themes (no template) | 100% |
| `edited_sales_report.xlsx` | edit of `sales_report_template.xlsx` | 100% |
| `generated_budget.xlsx` | new workbook in the template's design | 100% |

---

## Layout preservation & validation

- **Edits never rebuild the file.** Operations target the original outline ids (`p3`, `s2.sh3`, `t0.r1.c2`,
  sheet cells) and copy run/paragraph/cell formatting from neighbours, so fonts, numbering, masters, headers,
  logos, charts and grouped shapes stay intact.
- **Excel-aware row insertion.** `insert_rows` shifts formulas, SUM ranges, merged cells, conditional formatting,
  data validation, tables, defined names and chart ranges exactly like Excel — totals stay correct.
- **Generation reuses the template** (styles, slide layouts, column formats); without a template, themed decks
  are built from in-memory prototype decks.
- **Validator** compares output vs template (page setup, margins, fonts, styles, masters/layouts, sheet formats,
  logos) and returns a score with the reasons; below threshold the Planner gets the feedback and retries.

## Citations and traceability

Sources from the web, uploaded documents and SQL results are numbered once per turn (`S1…`). The writer must
cite them inline; chips in the UI show title, URL or file + page/chunk; generated documents end with a
*Sources* section. Prompts forbid inventing facts, numbers or contact details not in the sources.

---

## Security

| Area | Measure |
|---|---|
| Auth | bcrypt passwords, JWT in an **HttpOnly, Secure, SameSite=Lax** cookie, timing-equalised login, rate limits on auth and chat, Google ID-token verification (audience, issuer, verified email) |
| Isolation | Every session/file/message query is scoped to the owner; attachments are filtered to the chat's own files |
| Uploads | Size limits, extension and OOXML package checks (macro-enabled files rejected), opaque storage keys (no user paths), zip-bomb and **external-link (SSRF/LFI) rejection** in OOXML packages, `defusedxml` |
| Data agent | Read-only SQL (SELECT/WITH only), no file functions, memory/time limits |
| Web | CSP, HSTS, X-Frame-Options DENY, nosniff, Referrer-Policy, Permissions-Policy |
| Deployment | Backend reachable only through the Cloudflare proxy (shared secret, constant-time check); secrets only in environment variables, never in Git |
| Dependencies | `pip-audit` and `npm audit`: 0 known vulnerabilities at submission |

## Scale & performance

Measured with `scripts/benchmark.py` (details in [docs/benchmarks.md](docs/benchmarks.md)):
**5 GB CSV / 93 M rows** ingested with ~0.6 GB peak RAM and queried in 3–10 s; **200 MB of text → 259 k chunks**
indexed with flat memory. Uploads are chunked (8 MB), ingestion runs in background workers.

## Tests

```bash
cd backend
pytest -q        # 60 tests: agents (scripted LLM), documents, auth/security, ingestion, deployment proxy
```

The chat tests drive the real LangGraph workflow with a scripted LLM, so they are deterministic and need no keys.

## Deployment

Live: **Cloudflare Pages** (frontend + `/api` proxy function) → **Render** (Docker backend, free plan) →
**Supabase** Postgres + **Pinecone**. Step-by-step guide, alternatives (Railway, Oracle Cloud) and the
keep-awake workflow: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## Project structure

```
backend/
  app/
    agents/        graph.py (LangGraph), nodes.py (10 agents), prompts.py, state.py
    documents/     analyzer/ editor/ generator/ (themes, logos, figures) validator.py convert.py pdf_layout.py
    rag/           embeddings.py, vector_store.py (Pinecone / local), retrieval.py, stream_text.py
    data/          engine.py (DuckDB over Parquet)
    tools/         web_search.py
    api.py         REST + SSE endpoints      services.py   chat turn orchestration
    auth.py        JWT / Google sign-in      jobs.py, worker.py, ingest.py   background ingestion
  migrations/      Alembic
  scripts/         sample templates/outputs, benchmark, set_database_url
  tests/           pytest suite
frontend/
  src/             App, components (AuthScreen, Sidebar, MessageView, Composer, FilesPanel), api.ts, styles.css
  functions/api/   Cloudflare Pages proxy
samples/           templates/ and outputs/
docs/              ARCHITECTURE.md, DEPLOYMENT.md, benchmarks.md
deploy/oracle/     optional self-hosted stack (Caddy + Postgres + API + worker)
Dockerfile, docker-compose.yml, render.yaml
```

## API reference

Interactive docs at `/docs` (Swagger) when running locally. Main endpoints:

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/auth/register` · `/api/auth/login` · `/api/auth/google` · `/api/auth/logout` | Authentication |
| GET | `/api/auth/me` | Current user |
| GET/POST | `/api/sessions` | List / create chats |
| GET/PATCH/DELETE | `/api/sessions/{id}` | Chat with messages and files / rename / delete |
| POST | `/api/sessions/{id}/files` | Upload files (multipart) |
| POST/PUT | `/api/sessions/{id}/uploads`, `/api/uploads/{id}/chunks/{n}`, `/api/uploads/{id}/complete` | Chunked uploads for big files |
| GET | `/api/files/{id}` · `/api/files/{id}/download` | File details (analysis) / download |
| POST | `/api/sessions/{id}/messages` | Run a chat turn (SSE stream of agent steps, or JSON with `stream:false`) |
| GET | `/api/health` | Health of DB, LLM, embeddings, vector store, search |

## Limitations & honest notes

- **PDFs are read, summarised, cited and re-laid out, but their text is not edited in place**; the app explains
  this and offers to write an editable Word version.
- Free tiers: Groq/Gemini rate limits can slow answers; Render's free plan sleeps after 15 minutes
  (a GitHub Action keeps it awake) and its disk is temporary — accounts and chats persist in Postgres, but old
  file downloads must be regenerated after a restart.
- Built-in themes apply to decks; Word/Excel files without a template use a clean default design.

---

Built by **Kuldip** for the NextAstra AI Engineer assignment.
