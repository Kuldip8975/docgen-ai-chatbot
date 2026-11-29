"""The agents of the LangGraph workflow.

supervisor → analyst → researcher → planner → builder → validator → responder
(answer/research/chat turns go researcher → answerer → responder).

Every node returns a partial state update and appends a step to `trace`, which
the UI streams as the agents' progress. Nodes reach storage only through the
`services` object passed in the graph config, so the graph is testable.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Protocol

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig

from app.agents import prompts
from app.agents.state import (
    AgentState,
    Answer,
    DocxPlan,
    EditPlan,
    PptxPlan,
    RouteDecision,
    SQLPlan,
    XlsxPlan,
)
from app.core.config import settings
from app.documents.analyzer import analyze, layout_summary, outline_for_llm
from app.documents.common import DocumentError
from app.documents.editor.docx_editor import apply_docx_operations
from app.documents.editor.pptx_editor import apply_pptx_operations
from app.documents.editor.xlsx_editor import apply_xlsx_operations
from app.documents.generator.docx_generator import blank_docx_template, generate_docx
from app.documents.generator.pptx_generator import blank_pptx_template, generate_pptx
from app.documents.generator.themes import THEMES, add_logos, extract_figures, extract_logos, pick_themes, themed_pptx_template
from app.documents.generator.xlsx_generator import blank_xlsx_template, generate_xlsx
from app.documents.validator import validate_layout
from app.llm import LLMUnavailable, structured, text
from app.rag.retrieval import retrieve
from app.tools.web_search import web_search

logger = logging.getLogger(__name__)
OFFICE = {"docx", "pptx", "xlsx"}


class Services(Protocol):
    def file_bytes(self, file_id: str) -> bytes: ...
    def file_analysis(self, file_id: str) -> Dict[str, Any]: ...
    def query(self, sql: str) -> Any: ...
    def content_summary(self, file_id: str) -> Dict[str, Any]: ...
    def save_output(self, data: bytes, ext: str, filename: str, parent_id: Optional[str], analysis: Dict[str, Any],
                    validation: Dict[str, Any], new_version: bool = True) -> Dict[str, Any]: ...


def _services(config: RunnableConfig) -> Services:
    return config["configurable"]["services"]


def _step(agent: str, detail: str, **extra) -> Dict[str, Any]:
    return {"trace": [{"agent": agent, "detail": detail, **extra}]}


def _history(state: AgentState, limit: int = settings.history_messages) -> List[BaseMessage]:
    msgs: List[BaseMessage] = []
    for m in (state.get("history") or [])[-limit:]:
        content = (m.get("content") or "")[:600]
        msgs.append(HumanMessage(content) if m.get("role") == "user" else AIMessage(content))
    return msgs


def _files_text(files: List[Dict[str, Any]], attachments: List[str]) -> str:
    if not files:
        return "(no files in this chat)"
    lines = []
    for f in files[-15:]:
        origin = f"generated v{f['version']} from {f['parent_id']}" if f.get("parent_id") else f["kind"]
        new = " [attached to this message]" if f["id"] in attachments else ""
        status = f" [still processing: {f.get('stage')}]" if f.get("status") in ("queued", "processing") else ""
        status = " [FAILED to process]" if f.get("status") == "failed" else status
        tables = f" tables: {', '.join(d['table'] + ' (' + format(d['rows'], ',') + ' rows)' for d in f.get('datasets') or [])}" if f.get("datasets") else ""
        lines.append(f"- {f['id']} | {f['filename']} | {origin}{new}{status}{tables}")
    return "\n".join(lines)


def _schema_text(datasets: List[Dict[str, Any]], max_chars: int = 5000) -> str:
    parts = []
    for d in datasets:
        cols = ", ".join(f"{c['name']} {c['type']}" + (f" [{c['min']} … {c['max']}]" if c.get("min") is not None else "") for c in d["columns"][:60])
        sample = "\n".join("   | " + " | ".join(str(v)[:25] for v in row) for row in (d.get("sample") or [])[:3])
        parts.append(f'TABLE "{d["table"]}" ({d["rows"]:,} rows, from {d["filename"]}{", sheet " + d["sheet"] if d.get("sheet") else ""})\n'
                     f"  columns: {cols}\n  sample rows:\n{sample}")
    text = "\n\n".join(parts)
    return text if len(text) <= max_chars else text[:max_chars] + "\n… (truncated)"


def _sources_text(sources: List[Dict[str, Any]], per_source: int = 700, data_chars: int = 4000) -> str:
    """Numbered sources for prompts. SQL results get a bigger budget: they are exact data
    the answer must not miss (a cut-off table makes the model think rows are missing)."""
    if not sources:
        return "(no sources)"
    out = []
    for s in sources:
        is_data = s.get("type") == "data"
        where = "SQL query on your data" if is_data else (s.get("url") or s.get("title"))
        limit = data_chars if is_data else per_source
        if s.get("type") == "summary":  # whole-document notes: they ARE the document for this turn
            where, limit = f"notes on the whole file {s.get('title')}", 14000
        out.append(f"[{s['id']}] {s.get('title') or ''} ({where})\n{(s.get('text') or '')[:limit]}")
    return "\n\n".join(out)


def _default_target(state: AgentState, wanted_ext: Optional[set] = None) -> Optional[Dict[str, Any]]:
    """Newest relevant file: attached now > newest generated > newest upload."""
    files = state.get("files") or []
    exts = wanted_ext or OFFICE
    attached = [f for f in files if f["id"] in (state.get("attachments") or []) and f["ext"] in exts]
    if attached:
        return attached[-1]
    office = [f for f in files if f["ext"] in exts]
    return office[-1] if office else None


# ── 1. supervisor ─────────────────────────────────────────────────────────

_STYLE_Q = re.compile(r"\b(stylish|style|styled|theme|themes|design|designs|beautiful|attractive|colou?rful|modern|fancy|"
                      r"professional look|look better|better look|logos?|redesign|re-design|different look)\b", re.I)
_IMAGES_Q = re.compile(r"\b(images?|pictures?|pics?|photos?|screenshots?|figures?|diagrams?|graphs?|charts?|visuals?|"
                       r"illustrations?|photo|chitra|phota)\b", re.I)
# a creation verb followed (within the sentence, without "in/from/of the …" in between) by a document noun:
# "write a one-page brief", "make 2 ppts", "create a budget sheet", "ek report banav" (Marathi: noun first)
_CREATE_Q = re.compile(r"\b(?:write|create|make|generate|draft|prepare|build|produce)\b"
                       r"(?:(?!\b(?:in|from|of|about|on|by|within|inside)\b)[^.?!]){0,80}?\b"
                       r"(brief|report|document|docx|word file|memo|proposal|letter|deck|presentation|ppt|pptx|slides?|"
                       r"spreadsheet|sheet|excel|xlsx|workbook)s?\b"
                       r"|\b(brief|report|document|memo|deck|presentation|ppt|slides?|sheet|excel)\b\W+(?:\w+\W+){0,3}?banav\w*", re.I)
_FACT_Q = re.compile(r"\b(who|what|where|when|which|whose|how (?:many|much|to)|find|search|look up|tell me|list|details?|information|info|kon|kuth\w*|kay|kiti)\b|\?", re.I)
_PDF_EDIT_Q = re.compile(r"\b(edit|replace|fix|correct|modify|rewrite|change\b[^.?!]{0,60}\bto\b|badal\w*|sudhar\w*)", re.I)
_VARIANTS_Q = re.compile(r"\b([23]|two|three|don|teen)\s+(?:(?:different|stylish|alag|alternative|more|new)\s+)*"
                         r"(ppts?|pptx|decks?|presentations?|designs?|versions?|options?|variants?|themes?|styles?)\b", re.I)


def _root(f: Dict[str, Any], by_id: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    while f.get("parent_id") in by_id:
        f = by_id[f["parent_id"]]
    return f


def supervisor(state: AgentState, config: RunnableConfig) -> Dict[str, Any]:
    user = (f"Files in this chat:\n{_files_text(state.get('files') or [], state.get('attachments') or [])}\n\n"
            + (f"Queryable tables: {', '.join(d['table'] + ' (' + ', '.join(c['name'] for c in d['columns'][:12]) + ')' for d in state['datasets'])}\n\n" if state.get("datasets") else "")
            + f"New message: {state['user_message']}")
    try:
        route = structured(RouteDecision, prompts.SUPERVISOR, user, fast=True, history=_history(state, 6), max_tokens=700)
    except LLMUnavailable as exc:
        return {"route": {"intent": "error", "error": str(exc)}, **_step("Supervisor", "Language model unavailable", status="error")}

    decision = route.model_dump()
    model_clarified = decision["intent"] == "clarify"
    by_id = {f["id"]: f for f in state.get("files") or []}
    if decision.get("target_file_id") not in by_id:
        decision["target_file_id"] = None
    target0 = by_id.get(decision.get("target_file_id") or "")
    if decision["intent"] == "edit" and target0 and target0["ext"] == "pdf":
        decision["intent"] = "convert"  # page size/orientation is the only change we make to PDFs
    if decision["intent"] == "convert":
        decision["output_format"] = "pdf"
        # page options only when the user actually asked for them (models like to fill optional fields)
        msg = state["user_message"].lower()
        if not re.search(r"\b(a[345]|letter|legal)\b", msg):
            decision["page_size"] = None
        if not re.search(r"landscape|portrait|horizontal|vertical|aadva|ubha", msg):
            decision["orientation"] = None
        if not re.search(r"per (page|sheet)|handout|\b[124]\s*(slides?|pages?)\s*(on|in|per)|\bn-?up\b|[24]-?up\b", msg):
            decision["pages_per_sheet"] = None
    if decision["intent"] in ("edit", "analyze", "convert") and not decision["target_file_id"]:
        default = _default_target(state, OFFICE | {"pdf"} if decision["intent"] == "convert" else None)
        decision["target_file_id"] = default["id"] if default else None
    msg = state["user_message"]
    if re.search(r"\blogos?\b", msg, re.I):
        decision["use_logos"] = True
    # pictures only when the user asks for them (the model sometimes sets the flag on its own, and an
    # unrequested "no pictures found" notice confuses users)
    decision["use_images"] = bool(_IMAGES_Q.search(msg))
    # "make it stylish / another design / 2 versions" on a deck WE generated (no template behind it) is a
    # re-design: build it again in built-in themes, from the same sources, instead of a no-op text edit
    target_e = by_id.get(decision.get("target_file_id") or "")
    if decision["intent"] == "edit" and target_e and target_e["ext"] == "pptx" and (_STYLE_Q.search(msg) or _IMAGES_Q.search(msg)):
        root = _root(target_e, by_id)
        if root["kind"] == "generated":
            uploads = [f for f in state.get("files") or [] if f["kind"] == "upload" and f["ext"] in ("pdf", "docx", "txt", "md")
                       and f.get("status", "ready") == "ready"]
            decision.update(intent="generate", output_format="pptx", target_file_id=None,
                            source_file_ids=decision.get("source_file_ids") or [f["id"] for f in uploads[-2:]] or [target_e["id"]])
            if not _STYLE_Q.search(msg):  # "add the images" keeps the look of the deck being rebuilt
                decision["keep_design_of"] = target_e["id"]
    m = _VARIANTS_Q.search(msg)
    if m:
        word = m.group(1).lower()
        decision["variants"] = {"two": 2, "don": 2, "three": 3, "teen": 3}.get(word) or int(word)
    decision["variants"] = max(1, min(int(decision.get("variants") or 1), 3))
    # "write a brief / make a deck / create a sheet ..." asks for a FILE, even when it also says "research":
    # models sometimes answer such requests in chat (intent research/answer) instead of generating
    create = _CREATE_Q.search(msg)
    if create and decision["intent"] in ("research", "answer", "chat", "summarize", "clarify"):
        noun = (create.group(1) or create.group(2)).lower()
        wanted = ("pptx" if re.match(r"deck|presentation|ppt|slide", noun) else
                  "xlsx" if re.match(r"spreadsheet|sheet|excel|xlsx|workbook", noun) else None)
        template = None
        if re.search(r"\b(template|design|format|style|layout)\b", msg, re.I):
            office = [f for f in state.get("files") or [] if f["ext"] in OFFICE]
            pool = [f for f in office if f["id"] in (state.get("attachments") or [])] or office
            template = next((f for f in reversed(pool) if wanted in (None, f["ext"])), None)
        uploads = [f["id"] for f in state.get("files") or [] if f["kind"] == "upload" and f["ext"] not in OFFICE
                   and f.get("status", "ready") == "ready" and f["id"] in (state.get("attachments") or [])]
        decision.update(intent="generate", output_format=wanted or (template["ext"] if template else "docx"),
                        target_file_id=template["id"] if template else None,
                        source_file_ids=decision.get("source_file_ids") or uploads,
                        use_web=decision.get("use_web") or decision["intent"] == "research"
                        or bool(re.search(r"\b(research|web|internet|online|latest|current|news)\b", msg, re.I)),
                        search_query=decision.get("search_query") or msg)
    # "edit / fix / replace … in this PDF" (no new document, no page-layout change) always gets the same honest
    # answer, whatever intent the model picked (it varies between answer, chat, edit and generate)
    pdf_in_play = next((f for f in reversed(state.get("files") or []) if f["ext"] == "pdf"
                        and (f["id"] in (state.get("attachments") or []) or f["id"] == decision.get("target_file_id"))), None)
    office_in_play = any(f["ext"] in OFFICE and (f["id"] in (state.get("attachments") or []) or f["id"] == decision.get("target_file_id"))
                         for f in state.get("files") or [])
    if (pdf_in_play and not office_in_play and _PDF_EDIT_Q.search(msg) and not _CREATE_Q.search(msg)
            and not re.search(r"\b(a[345]|letter|legal|landscape|portrait|per (page|sheet))\b", msg, re.I)
            and decision["intent"] in ("answer", "chat", "edit", "generate", "convert", "clarify")):
        decision.update(intent="convert", target_file_id=pdf_in_play["id"], output_format="pdf",
                        page_size=None, orientation=None, pages_per_sheet=None)
    if decision["intent"] == "generate" and decision.get("output_format") == "pdf":
        attached_pdf = next((f for f in reversed(state.get("files") or []) if f["ext"] == "pdf"
                             and (f["id"] in (state.get("attachments") or []) or f["id"] == decision.get("target_file_id"))), None)
        if attached_pdf and not _CREATE_Q.search(msg):
            # "edit this pdf": not a new document. Route to the PDF branch, which explains the options honestly.
            decision.update(intent="convert", target_file_id=attached_pdf["id"], page_size=None, orientation=None, pages_per_sheet=None)
        else:
            # "make a PDF report on X": write it as Word (editable, layout-checked), then also export it to PDF
            decision.update(output_format="docx", export_pdf=True)
    if decision["intent"] == "generate":
        if not decision.get("output_format"):
            target = by_id.get(decision.get("target_file_id") or "")
            decision["output_format"] = target["ext"] if target and target["ext"] in OFFICE else "docx"
        if not decision.get("target_file_id"):
            attached = _default_target(state, {decision["output_format"]})
            if attached and attached["id"] in (state.get("attachments") or []):
                decision["target_file_id"] = attached["id"]
        target = by_id.get(decision.get("target_file_id") or "")
        if target and target["ext"] != decision["output_format"]:
            decision["target_file_id"] = None  # a template must be the same format
    if decision["intent"] in ("edit", "analyze", "convert") and not decision["target_file_id"]:
        decision["intent"] = "clarify"
        decision["clarifying_question"] = "Please attach the DOCX, PPTX or XLSX file you want me to work on."
    if decision["intent"] == "convert" and by_id[decision["target_file_id"]]["ext"] not in OFFICE | {"pdf"}:
        decision["intent"] = "clarify"
        decision["clarifying_question"] = "I can export DOCX, PPTX and XLSX files to PDF. Please attach one of those."
    # a PDF with no page-layout change requested: "converting" it would hand back an identical copy and
    # look like success. Content edits inside a PDF are not supported, so say so and offer what works.
    if (decision["intent"] == "convert" and by_id[decision["target_file_id"]]["ext"] == "pdf"
            and not any(decision.get(k) for k in ("page_size", "orientation", "pages_per_sheet"))):
        name = by_id[decision["target_file_id"]]["filename"]
        decision["intent"] = "clarify"
        decision["clarifying_question"] = (
            f"**{name}** is a PDF, and a PDF's text can't be edited in place: it is a fixed print layout, so changed "
            "words would no longer fit their lines and fonts. Here is what I can do instead:\n\n"
            "1. **Edit the original file:** attach the Word, PowerPoint or Excel file this PDF was made from. I'll make your "
            "change with the layout preserved and export a new PDF.\n"
            "2. **Build a new document from it:** e.g. *\"make a Word report from this PDF with the title changed to …\"* "
            "or *\"make a presentation from this PDF\"* (its logo and figures are reused).\n"
            "3. **Change the pages:** paper size (A4, A3, Letter, Legal), portrait/landscape, or 2/4 pages per sheet.\n"
            "4. **Ask about it:** summaries (in any language) and questions with page citations.")
    if decision["intent"] == "edit" and by_id[decision["target_file_id"]]["ext"] not in OFFICE:
        decision["intent"] = "clarify"
        decision["clarifying_question"] = "I can edit DOCX, PPTX and XLSX files while keeping their layout. Please attach one of those."
    # design questions ("fonts", "page size", "margins", "logo position"...) go to the layout analyst
    # (not "design"/"layout"/"colors": "explain the system design" is a content question)
    design_q = re.search(r"\b(fonts?|typefaces?|page sizes?|paper sizes?|margins?|logo position|orientation|headers? and footers?|"
                         r"slide masters?|formatting)\b", state["user_message"], re.I)
    if decision["intent"] in ("answer", "summarize", "chat") and design_q:
        candidates = [f for f in state.get("files") or [] if f["ext"] in OFFICE | {"pdf"}]
        target = by_id.get(decision.get("target_file_id") or "") or next(
            (f for f in reversed(candidates) if f["id"] in (state.get("attachments") or [])), candidates[-1] if candidates else None)
        if target is not None and target["ext"] in OFFICE | {"pdf"}:
            decision.update(intent="analyze", target_file_id=target["id"], source_file_ids=[])
    # whole-document inputs: keep only real, processed files of this chat
    decision["source_file_ids"] = [i for i in decision.get("source_file_ids") or []
                                   if i in by_id and by_id[i].get("status", "ready") == "ready" and i != decision.get("target_file_id")][:3]
    if decision["intent"] == "summarize" and not decision["source_file_ids"]:
        attached = [f for f in state.get("files") or [] if f["id"] in (state.get("attachments") or []) and f.get("status", "ready") == "ready"]
        pool = attached or [f for f in state.get("files") or [] if f["kind"] == "upload" and f.get("status", "ready") == "ready"]
        if pool:
            decision["source_file_ids"] = [pool[-1]["id"]]
        else:
            decision["intent"] = "clarify"
            decision["clarifying_question"] = "Please attach the file you want me to explain."
    if decision["intent"] == "analyze" and decision.get("target_file_id") and by_id[decision["target_file_id"]]["ext"] not in OFFICE | {"pdf"}:
        decision.update(intent="summarize", source_file_ids=[decision["target_file_id"]], target_file_id=None)
    knowledge = [f for f in state.get("files") or [] if f["kind"] == "upload" and f.get("status", "ready") == "ready"]
    if decision["intent"] == "clarify" and knowledge and not decision.get("target_file_id"):
        # the model cannot see file contents; a question with files present should be searched, not bounced
        decision.update(intent="answer", use_documents=True, clarifying_question=None)
    if (model_clarified and decision["intent"] == "clarify" and not knowledge and not decision.get("target_file_id")
            and _FACT_Q.search(msg)):
        # "who heads the Pune office?": a factual question with nothing uploaded is looked up on the web,
        # not bounced back to the user
        decision.update(intent="research", use_web=True, clarifying_question=None, search_query=None)
    if decision["intent"] in ("answer", "research") and not decision.get("search_query"):
        decision["search_query"] = state["user_message"]
    if decision["intent"] == "research":
        decision["use_web"] = True
    if decision["intent"] == "answer" and any(f["kind"] == "upload" for f in state.get("files") or []):
        decision["use_documents"] = True
    if decision["intent"] == "data":
        decision["use_data"] = True
    if decision.get("use_data") and not state.get("datasets"):
        if decision["intent"] == "data":
            decision["intent"] = "clarify"
            decision["clarifying_question"] = "Please attach the data (CSV, Excel, JSON or Parquet) you want me to analyze."
        decision["use_data"] = False

    detail = f"Intent: {decision['intent']}"
    if decision.get("target_file_id"):
        detail += f" · file: {by_id[decision['target_file_id']]['filename']}"
    if decision.get("output_format") and decision["intent"] == "generate":
        detail += f" · format: {decision['output_format'].upper()}"
    return {"route": decision, "revisions": 0, "feedback": [], **_step("Supervisor", detail)}


# ── 2. document analyst ───────────────────────────────────────────────────

def _deck_theme(svc: Services, file_id: Optional[str]) -> Optional[str]:
    """The built-in theme a deck we generated was made with (recorded in its core properties)."""
    if not file_id:
        return None
    try:
        from io import BytesIO

        from pptx import Presentation

        title = Presentation(BytesIO(svc.file_bytes(file_id))).core_properties.title or ""
    except Exception:
        return None
    return next((k for k, t in THEMES.items() if title == f"{t['label']} theme"), None)


def analyst(state: AgentState, config: RunnableConfig) -> Dict[str, Any]:
    route = state["route"]
    svc = _services(config)
    file_id = route.get("target_file_id")
    if not file_id:
        ext = route.get("output_format") or "docx"
        if ext == "pptx":
            generated = sum(1 for f in state.get("files") or [] if f["ext"] == "pptx" and f["kind"] == "generated")
            themes = pick_themes(state["user_message"], route.get("variants") or 1, offset=generated)
            if route.get("keep_design_of"):  # rebuilding our deck(s): keep the design(s) of the latest ones
                recent = [f["id"] for f in state.get("files") or [] if f["ext"] == "pptx" and f["kind"] == "generated"]
                kept = [t for t in dict.fromkeys(_deck_theme(svc, i) for i in recent[-len(themes):]) if t]
                if kept:
                    themes = kept
            labels = ", ".join(THEMES[t]["label"] for t in themes)
            return {"target": None, "outline": "", "layout": f"Built-in theme(s): {labels}", "themes": themes,
                    **_step("Document Analyst", f"No template given; designing with the built-in theme(s): {labels}")}
        return {"target": None, "outline": "", "layout": f"Default {ext.upper()} design",
                **_step("Document Analyst", f"No template given; using the default {ext.upper()} design")}
    target = next(f for f in state["files"] if f["id"] == file_id)
    analysis = svc.file_analysis(file_id)
    previous = next((m["content"] for m in reversed(state.get("history") or []) if m.get("role") == "user"), "")
    outline = outline_for_llm(analysis, focus=f"{state['user_message']} {previous}")
    layout = layout_summary(analysis)
    update: Dict[str, Any] = {"target": target, "outline": outline, "layout": layout}
    if route["intent"] == "analyze":
        summary = {k: analysis.get(k) for k in ("summary", "page_setup", "headers_footers", "theme", "styles", "fonts_used",
                                                   "colors_used", "images", "slide_size_cm", "pictures", "paper_sizes",
                                                   "outline", "metadata") if analysis.get(k)}
        if analysis.get("masters"):
            summary["masters"] = [{"name": m["name"], "layouts": [l["name"] for l in m["layouts"]],
                                   "decorations": [{k: d[k] for k in ("kind", "name", "left_cm", "top_cm", "width_cm", "height_cm")} for d in m["decorations"]]}
                                  for m in analysis["masters"]]
        if analysis.get("sheets"):
            summary["sheets"] = [{k: s[k] for k in ("name", "dimensions", "header_row", "headers", "header_style", "data_style",
                                                     "column_widths", "merged_cells", "freeze_panes", "conditional_formatting", "tables",
                                                     "images", "charts", "formula_count")} for s in analysis["sheets"]]
        user = (f"File: {target['filename']}\nQuestion: {state['user_message']}\n\nStructural analysis (JSON):\n"
                f"{json.dumps(summary, default=str)[:7000]}\n\nContent outline:\n{outline[:2500]}")
        try:
            update["answer"] = text(prompts.ANALYST, user, max_tokens=1200)
        except LLMUnavailable:
            update["answer"] = f"**Layout of {target['filename']}**\n\n{layout}"
    return {**update, **_step("Document Analyst", f"Analysed {target['filename']}: {layout[:160]}")}


# ── 3. researcher (RAG + web) ─────────────────────────────────────────────

def researcher(state: AgentState, config: RunnableConfig) -> Dict[str, Any]:
    route = state["route"]
    query = route.get("search_query") or state["user_message"]
    sources: List[Dict[str, Any]] = []
    notes = []
    target_id = (state.get("target") or {}).get("id")
    if route.get("use_documents"):
        knowledge = [f["id"] for f in state.get("files") or [] if f["kind"] == "upload" and f["id"] != target_id]
        if not knowledge and route["intent"] in ("answer", "research", "chat"):
            knowledge = [f["id"] for f in state.get("files") or [] if f["kind"] == "upload"]
        if knowledge:
            docs = retrieve(state["session_id"], query, file_ids=knowledge)
            sources += docs
            notes.append(f"{len(docs)} passage(s) from your files")
    svc = _services(config)
    for fid in route.get("source_file_ids") or []:
        f = next((x for x in state.get("files") or [] if x["id"] == fid), None)
        name = f["filename"] if f else fid
        try:
            summary = svc.content_summary(fid)
        except LLMUnavailable as exc:
            logger.warning("Summary failed for %s: %s", fid, exc)
            notes.append(f"no notes for {name} ({exc})")
            continue
        sources.append({"type": "summary", "title": name, "file_id": fid, "engine": summary.get("engine"), "text": summary["notes"]})
        notes.append(f"whole-document notes for {name} ({summary.get('input_chars', 0):,} chars read)")
    if route.get("use_web"):
        web = web_search(query)
        sources += web
        notes.append(f"{len(web)} web result(s)")
    for i, s in enumerate(sources, start=1):
        s["id"] = f"S{i}"
    detail = ("Found " + " and ".join(notes)) if notes else "No research needed"
    return {"sources": sources, **_step("Researcher", detail, query=query if notes else None)}


# ── 3b. data analyst (text-to-SQL on DuckDB) ──────────────────────────────

def _result_markdown(columns: List[str], rows: List[List[Any]], limit: int = 25) -> str:
    def fmt(v):
        if isinstance(v, float):
            return f"{v:,.2f}"
        if isinstance(v, int) and not isinstance(v, bool):
            return f"{v:,}"
        return str(v).replace("|", "/")[:60]
    head = "| " + " | ".join(columns) + " |\n|" + "---|" * len(columns)
    body = "\n".join("| " + " | ".join(fmt(v) for v in r) + " |" for r in rows[:limit])
    return head + ("\n" + body if body else "")


def data_analyst(state: AgentState, config: RunnableConfig) -> Dict[str, Any]:
    route = state["route"]
    if not route.get("use_data") or not state.get("datasets"):
        return {}
    svc = _services(config)
    schema = _schema_text(state["datasets"])
    request = state["user_message"]
    sources = list(state.get("sources") or [])
    feedback = ""
    results: List[Dict[str, Any]] = []
    for attempt in range(3):
        try:
            plan = structured(SQLPlan, prompts.DATA, f"Tables:\n{schema}\n\nRequest: {request}{feedback}",
                              history=_history(state, 4), max_tokens=1500)
        except LLMUnavailable as exc:
            return _step("Data Analyst", str(exc), status="error")
        results, errors = [], []
        for q in plan.queries[:3]:
            try:
                r = svc.query(q.sql)
                results.append({"purpose": q.purpose, "sql": q.sql, "result": r})
            except Exception as exc:  # QueryError: bad SQL, timeout, forbidden statement
                errors.append(f"{q.sql}\n-> {exc}")
        if not errors:
            break
        feedback = "\n\nThese queries failed; fix them:\n" + "\n".join(errors)
    if not results:
        logger.warning("Data analyst failed: %s", feedback)
        last = feedback.strip().splitlines()[-1][:200] if feedback else ""
        return _step("Data Analyst", f"Could not build a working SQL query ({last})", status="error")

    n = len(sources)
    for i, item in enumerate(results, start=n + 1):
        r = item["result"]
        table = _result_markdown(r.columns, r.rows)
        more = f"\n(showing first {len(r.rows)} rows; more exist)" if r.truncated else ""
        sources.append({"id": f"S{i}", "type": "data", "title": item["purpose"], "sql": item["sql"],
                        "columns": r.columns, "rows": r.rows[:200], "row_count": len(r.rows), "elapsed_ms": r.elapsed_ms,
                        "text": f"SQL: {item['sql']}\nResult ({len(r.rows)} rows{', truncated' if r.truncated else ''}):\n{table}{more}"})
    total_ms = sum(x["result"].elapsed_ms for x in results)
    rows_scanned = sum(d["rows"] for d in state["datasets"])
    return {"sources": sources, **_step("Data Analyst", f"Ran {len(results)} SQL quer{'y' if len(results) == 1 else 'ies'} over {rows_scanned:,} rows in {total_ms} ms")}


_ODD_CITE = re.compile(r"[【\[［(（]\s*(?:source\s*)?S\s*(\d+)\s*[】\]］)）]", re.I)


_CITE_GROUP = re.compile(r"[(\[【［]\s*(S\d+(?:\s*[,;]\s*S\d+)+)\s*[)\]】］]")


def normalize_citations(text: str) -> str:
    """Models sometimes write 【S1】, ［S1］, (S1) or (S1, S4); the UI and builders expect [S1][S4]."""
    text = _CITE_GROUP.sub(lambda m: "".join(f"[{x.strip()}]" for x in re.split(r"[,;]", m.group(1))), text or "")
    return _ODD_CITE.sub(lambda m: f"[S{m.group(1)}]", text)


# ── 4a. answerer (chat / answer / research) ───────────────────────────────

def answerer(state: AgentState, config: RunnableConfig) -> Dict[str, Any]:
    sources = state.get("sources") or []
    user = f"Sources:\n{_sources_text(sources, 900)}\n\nUser message: {state['user_message']}" if sources else state["user_message"]
    try:
        reply = structured(Answer, prompts.ANSWER, user, history=_history(state), max_tokens=1800).answer
    except LLMUnavailable as exc:
        if sources:
            reply = "The language model is unavailable, so here are the most relevant passages:\n\n" + \
                    "\n\n".join(f"**[{s['id']}] {s.get('title')}**: {(s.get('text') or '')[:400]}" for s in sources[:3])
        else:
            reply = f"Sorry, I can't answer right now: {exc}"
    reply = normalize_citations(reply)
    cited = len(set(re.findall(r"\[S(\d+)\]", reply)))
    return {"answer": reply, **_step("Writer", f"Drafted an answer citing {cited} source(s)")}


# ── 4b. planner (edit / generate) ─────────────────────────────────────────

def _xlsx_hint(analysis: Optional[Dict[str, Any]]) -> str:
    if not analysis or not analysis.get("sheets"):
        return "The header is on row 3, so data starts on row 4."
    s = analysis["sheets"][0]
    h = s.get("header_row") or 1
    return f"In the template the header is on row {h}, so the first data row is row {h + 1}."


def planner(state: AgentState, config: RunnableConfig) -> Dict[str, Any]:
    route = state["route"]
    intent = route["intent"]
    target = state.get("target")
    sources = state.get("sources") or []
    figure_update: Dict[str, Any] = {}
    if intent == "generate" and route.get("output_format") == "pptx" and route.get("use_images") and "figures" not in state:
        figure_update["figures"] = _source_figures(state, _services(config))
        state = {**state, **figure_update}
    feedback = state.get("feedback") or []
    fix = ("\n\nYour previous plan failed validation. Fix these problems:\n- " + "\n- ".join(feedback)) if feedback else ""
    src = f"\n\nSources:\n{_sources_text(sources)}" if sources else ""

    try:
        if intent == "edit":
            ext = target["ext"]
            user = (f"Document: {target['filename']}\nLayout: {state.get('layout')}\n\nOutline:\n{state['outline']}"
                    f"{src}\n\nUser request: {state['user_message']}{fix}")
            plan = structured(EditPlan, prompts.EDIT[ext], user, history=_history(state, 4), max_tokens=3500)
            result = {"plan": json.loads(normalize_citations(json.dumps({"mode": "edit", "ext": ext, **plan.model_dump()}, ensure_ascii=False)))}
            detail = f"Planned {len(plan.operations)} edit operation(s): {plan.summary}"
        else:
            ext = route.get("output_format") or "docx"
            schema = {"docx": DocxPlan, "pptx": PptxPlan, "xlsx": XlsxPlan}[ext]
            design = f"Template design: {state.get('layout')}\n" if target else ""
            figures = state.get("figures") or []
            if ext == "pptx" and figures:
                design += ("\nFigures available from the source document (show the relevant ones: set \"image\": \"F1\" on a "
                           "content slide, one per slide, each at most once; keep 2-4 short bullets on those slides, or none "
                           "to show the figure full size):\n"
                           + "\n".join(f"- {f['id']} (page {f['page']}): {f['caption']}" for f in figures) + "\n")
            extra = _xlsx_hint(_services(config).file_analysis(target["id"]) if target else None) if ext == "xlsx" else ""
            user = f"{design}{extra}{src}\n\nUser request: {state['user_message']}{fix}"
            plan = structured(schema, prompts.GENERATE[ext], user, history=_history(state, 4), max_tokens=5000)
            result = {"plan": json.loads(normalize_citations(json.dumps({"mode": "generate", "ext": ext, **plan.model_dump()}, ensure_ascii=False)))}
            size = len(getattr(plan, "blocks", None) or getattr(plan, "slides", None) or getattr(plan, "sheets", None) or [])
            unit = {"docx": "block", "pptx": "slide", "xlsx": "sheet"}[ext]
            detail = f"Wrote {size} {unit}(s): {plan.summary}"
    except LLMUnavailable as exc:
        return {"plan": {"mode": "error", "error": str(exc)}, **_step("Planner", str(exc), status="error")}
    if state.get("figures"):
        used = sum(1 for sl in result["plan"].get("slides") or [] if sl.get("image"))
        detail += f" · {used} of {len(state['figures'])} figure(s) from your document placed"
    return {**result, **figure_update, **_step("Planner", detail + (f" (revision {state.get('revisions', 0)})" if feedback else ""))}


# ── 5. builder ────────────────────────────────────────────────────────────

_CITE = re.compile(r"\s*\[S(\d+)\]")


_MD_EMPHASIS = re.compile(r"(\*\*|__)(.+?)\1")


def _cite_to_number(value: str) -> str:
    """[S1] → [1], and drop markdown emphasis that would show up as literal ** in Office files."""
    if not isinstance(value, str):
        return value
    return _CITE.sub(lambda m: f" [{m.group(1)}]", _MD_EMPHASIS.sub(r"\2", value))


_SLIDE_COUNT = re.compile(r"\b(\d{1,2})[\s-]*(?:slides?|pages?)\b(?![\s-]*per)", re.I)


def _fit_slide_count(plan: Dict[str, Any], message: str, sources: List[Dict[str, Any]]) -> Dict[str, Any]:
    """"A 6-slide deck" means 6 slides in total, the sources slide included: models often write more."""
    m = _SLIDE_COUNT.search(message)
    slides = plan.get("slides") or []
    if not m or not slides:
        return plan
    wanted = int(m.group(1))
    used = {f"S{n}" for n in re.findall(r"\[S(\d+)\]", json.dumps(slides))}
    budget = wanted - (1 if any(s["id"] in used for s in sources) else 0)
    if wanted < 2 or len(slides) <= budget:
        return plan
    first, last = slides[0], slides[-1]
    closing = last if last.get("kind") == "closing" and len(slides) > 1 else None
    middle = slides[1:-1] if closing else slides[1:]
    keep = max(budget - 1 - (1 if closing else 0), 0)
    return {**plan, "slides": [first, *middle[:keep], *([closing] if closing else [])]}


def _with_sources(plan: Dict[str, Any], sources: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Turn [S1] markers into [1] and append a sources section, so documents stay traceable."""
    used = sorted({int(n) for n in re.findall(r"\[S(\d+)\]", json.dumps(plan))})
    cited = [s for s in sources if int(s["id"][1:]) in used]
    ext = plan["ext"]

    def walk(obj):
        if isinstance(obj, dict):
            return {k: walk(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [walk(v) for v in obj]
        return _cite_to_number(obj)

    plan = walk(plan)
    if not cited:
        return plan
    # one reference line per distinct source (several chunks of one file share a line)
    grouped: Dict[str, List[str]] = {}
    for s in cited:
        label = s.get("title") or s.get("url") or "source"
        if s.get("url") and s.get("url") != label:
            label = f"{label} — {s['url']}"
        grouped.setdefault(label, []).append(s["id"][1:])
    refs = [f"[{', '.join(nums)}] {label}" for label, nums in grouped.items()]
    if ext == "docx":
        plan["blocks"] = plan["blocks"] + [{"type": "heading", "level": 2, "text": "Sources"}] + [{"type": "bullet", "text": r} for r in refs]
    elif ext == "pptx":
        plan["slides"] = plan["slides"] + [{"kind": "content", "title": "Sources", "bullets": refs[:8]}]
    elif ext == "xlsx":
        plan["sheets"] = plan["sheets"] + [{"name": "Sources", "headers": ["Citations", "Source"],
                                            "rows": [[", ".join(nums), label] for label, nums in grouped.items()]}]
    return plan


def builder(state: AgentState, config: RunnableConfig) -> Dict[str, Any]:
    plan = state.get("plan") or {}
    if plan.get("mode") == "error":
        return {"build_error": plan["error"], **_step("File Builder", "Skipped: no plan", status="error")}
    svc = _services(config)
    target = state.get("target")
    ext = plan["ext"]
    if plan["mode"] == "edit" and not plan.get("operations"):
        return {"build_error": None, "output_file": None, "no_change": True,
                **_step("File Builder", "Nothing to change", status="warn")}
    extras: List[Dict[str, Any]] = []
    try:
        if plan["mode"] == "edit":
            source = svc.file_bytes(target["id"])
            ops = [{k: _cite_to_number(v) for k, v in op.items()} for op in plan["operations"]]
            applier = {"docx": apply_docx_operations, "pptx": apply_pptx_operations, "xlsx": apply_xlsx_operations}[ext]
            data, log = applier(source, ops)
            detail = "; ".join(log)
        else:
            template = svc.file_bytes(target["id"]) if target else {"docx": blank_docx_template, "pptx": blank_pptx_template, "xlsx": blank_xlsx_template}[ext]()
            if ext == "pptx":
                plan = _fit_slide_count(plan, state.get("user_message") or "", state.get("sources") or [])
            full = _with_sources(plan, state.get("sources") or [])
            if ext == "docx":
                data = generate_docx(template, full["blocks"])
            elif ext == "pptx" and not target:
                themes = state.get("themes") or pick_themes(state["user_message"], 1)
                logos = _source_logos(state, svc)
                figs = {f["id"]: f for f in state.get("figures") or []}
                decks = [add_logos(generate_pptx(themed_pptx_template(t), full["slides"], figs), logos) for t in themes]
                data = decks[0]
                extras = [{"bytes": d, "ext": "pptx", "theme": t} for d, t in zip(decks[1:], themes[1:])]
                detail = (f"Generated {len(decks)} deck(s) in the {', '.join(THEMES[t]['label'] for t in themes)} theme(s)"
                          + (f" with {len(logos)} logo(s) from your document" if logos else ""))
            elif ext == "pptx":
                data = generate_pptx(template, full["slides"], {f["id"]: f for f in state.get("figures") or []})
                logos = _source_logos(state, svc) if (state.get("route") or {}).get("use_logos") else []
                data = add_logos(data, logos)
            else:
                data = generate_xlsx(template, {"sheets": full["sheets"]})
            if not (ext == "pptx" and not target):
                detail = f"Generated a {ext.upper()} " + (f"in the design of {target['filename']}" if target else "with the default design")
    except DocumentError as exc:
        return {"build_error": str(exc), "output_file": None, **_step("File Builder", f"Could not apply the plan: {exc}", status="retry")}
    except Exception as exc:  # unexpected rendering bug: report, don't crash the chat
        logger.exception("Builder failed")
        return {"build_error": f"{type(exc).__name__}: {exc}", "output_file": None, **_step("File Builder", "Rendering failed", status="error")}
    return {"build_error": None, "output_file": {"bytes": data, "ext": ext}, "extra_outputs": extras, **_step("File Builder", detail)}


def _source_docs(state: AgentState) -> List[Dict[str, Any]]:
    """The uploaded PDF/DOCX files a deck is built from, most relevant first."""
    by_id = {f["id"]: f for f in state.get("files") or []}
    route = state.get("route") or {}
    ids = list(route.get("source_file_ids") or [])
    ids += [s["file_id"] for s in state.get("sources") or [] if s.get("file_id")]
    ids += [f["id"] for f in state.get("files") or [] if f["id"] in (state.get("attachments") or [])]
    ids += [f["id"] for f in reversed(state.get("files") or []) if f["kind"] == "upload"]
    return [by_id[i] for i in dict.fromkeys(ids)
            if i in by_id and by_id[i]["kind"] == "upload" and by_id[i]["ext"] in ("pdf", "docx")]


def _source_figures(state: AgentState, svc: Services) -> List[Dict[str, Any]]:
    """Pictures (screenshots, charts, photos) of the source documents, numbered F1, F2... across files."""
    docs = _source_docs(state)[:2]
    out: List[Dict[str, Any]] = []
    for f in docs:
        try:
            figs = extract_figures(svc.file_bytes(f["id"]), f["ext"], limit=12 - len(out))
        except Exception as exc:  # pictures are a nicety; never fail the deck for them
            logger.info("No figures from %s: %s", f["filename"], exc)
            continue
        for fig in figs:
            suffix = f" ({f['filename']})" if len(docs) > 1 else ""
            out.append({**fig, "id": f"F{len(out) + 1}", "caption": fig["caption"] + suffix})
    return out


def _source_logos(state: AgentState, svc: Services) -> List[bytes]:
    """Logos from the documents the deck is built from (cover-page images of the PDF/DOCX)."""
    for f in _source_docs(state):
        try:
            logos = extract_logos(svc.file_bytes(f["id"]), f["ext"])
        except Exception as exc:  # logos are a nicety; never fail the deck for them
            logger.info("No logos from %s: %s", f["filename"], exc)
            continue
        if logos:
            return logos
    return []


# ── 6. validator ──────────────────────────────────────────────────────────

def validator(state: AgentState, config: RunnableConfig) -> Dict[str, Any]:
    revisions = state.get("revisions", 0)
    if state.get("no_change"):
        return {"validation": None, "feedback": [], **_step("Validator", "No edit operations: the file was left unchanged", status="warn")}
    if state.get("build_error"):
        return {"revisions": revisions + 1, "feedback": [state["build_error"]], "validation": None,
                **_step("Validator", f"Plan rejected: {state['build_error']}", status="retry")}
    svc = _services(config)
    out = state["output_file"]
    target = state.get("target")
    plan = state["plan"]
    after = analyze(out["bytes"], out["ext"])
    problems: List[str] = []
    if target:
        before = svc.file_analysis(target["id"])
        report = validate_layout(before, after, plan["mode"])
        problems += [f"Layout check failed: {c['name']} ({c['detail']})" for c in report["checks"] if not c["passed"]]
    else:
        themed = bool(state.get("themes")) and out["ext"] == "pptx"
        report = {"passed": True, "score": 100, "checks": [{"name": "Built-in theme applied" if themed else "Default design applied", "passed": True, "detail": ""}], "warnings": []}

    # citations must point at sources that exist
    known = {s["id"] for s in state.get("sources") or []}
    bad = sorted({f"S{n}" for n in re.findall(r"\[S(\d+)\]", json.dumps(plan))} - known)
    if bad:
        problems.append(f"Citations {', '.join(bad)} do not match any source; cite only {', '.join(sorted(known)) or 'nothing'}.")
    if plan["mode"] == "generate" and not after.get("summary"):
        problems.append("The generated file is empty.")

    if problems and revisions < settings.max_revisions:
        return {"revisions": revisions + 1, "feedback": problems, "validation": report,
                **_step("Validator", f"{len(problems)} issue(s) found, sending back to the planner", status="retry")}

    filename = plain_name = _output_name(state, plan)
    if state.get("extra_outputs") and state.get("themes"):  # several designs: name every file by its theme
        # the model may put "Design 1" / "Version 2" in the title; the theme label names each file instead
        base, _, ext_ = plain_name.rpartition(".")
        base = re.sub(r"_?(?:design|version|variant|option|style)_?(?:\d+|[a-e])(?=_|$)", "", base, flags=re.I).strip("_") or "presentation"
        filename = plain_name = f"{base}.{ext_}"
        filename = f"{base}_{THEMES[state['themes'][0]]['label'].replace(' ', '_')}.{ext_}"
    saved = svc.save_output(out["bytes"], out["ext"], filename, target["id"] if target else None, after, report,
                            new_version=plan["mode"] == "edit")
    artifacts = [saved["id"]]
    extra_saved = []
    for extra in state.get("extra_outputs") or []:
        base, dot, ext_ = plain_name.rpartition(".")
        name = f"{base}_{THEMES[extra['theme']]['label'].replace(' ', '_')}.{ext_}"
        x = svc.save_output(extra["bytes"], extra["ext"], name, None, analyze(extra["bytes"], extra["ext"]), report, new_version=False)
        artifacts.append(x["id"])
        extra_saved.append(x)
    if (state.get("route") or {}).get("export_pdf") and plan["mode"] == "generate" and out["ext"] in OFFICE:
        # the user asked for a PDF: deliver the validated document as PDF too (the editable file stays alongside)
        try:
            import io

            from pypdf import PdfReader

            from app.documents.convert import to_pdf

            pdf = to_pdf(out["bytes"], out["ext"])
            pages = len(PdfReader(io.BytesIO(pdf)).pages)
            x = svc.save_output(pdf, "pdf", filename.rsplit(".", 1)[0] + ".pdf", saved["id"], {"file_type": "pdf", "summary": {"pages": pages}},
                                report, new_version=False)
            artifacts.append(x["id"])
            extra_saved.append(x)
        except DocumentError as exc:
            problems.append(f"The PDF export failed ({exc}); the {out['ext'].upper()} file is ready.")
    detail = f"Layout fidelity {report['score']}% ({sum(c['passed'] for c in report['checks'])}/{len(report['checks'])} checks)"
    if report.get("warnings"):
        detail += f" · {len(report['warnings'])} warning(s)"
    return {"validation": report, "artifacts": artifacts, "output_file": {"ext": out["ext"], **saved}, "extra_saved": extra_saved,
            "feedback": problems, **_step("Validator", detail, status="ok" if report["passed"] else "warn")}


def _output_name(state: AgentState, plan: Dict[str, Any]) -> str:
    target = state.get("target")
    if plan["mode"] == "edit":
        base = re.sub(r"_v\d+$", "", target["filename"].rsplit(".", 1)[0])
        return f"{base}_v{target.get('version', 1) + 1}.{plan['ext']}"
    # drop any extension the model added ("brief.docx", "deck.json"), never glue it into the name
    raw = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", (plan.get("filename") or "document").strip())
    name = re.sub(r"[^A-Za-z0-9 _-]+", "", raw).strip().replace(" ", "_")[:60] or "document"
    return f"{name}.{plan['ext']}"


# ── 6b. converter (DOCX/PPTX/XLSX → PDF) ──────────────────────────────────

def converter(state: AgentState, config: RunnableConfig) -> Dict[str, Any]:
    import io
    import math

    from pypdf import PdfReader

    from app.documents.convert import to_pdf
    from app.documents.pdf_layout import PAPER_MM, page_sizes_mm, relayout

    svc = _services(config)
    route = state["route"]
    by_id = {f["id"]: f for f in state["files"]}
    target = by_id[route["target_file_id"]]
    # a follow-up on a PDF we produced ("now 2 per page") restarts from the original document
    # with the earlier page options carried over, instead of shrinking an already re-laid-out PDF
    previous: Dict[str, Any] = {}
    source = target
    while source["ext"] == "pdf" and source.get("parent_id") in by_id:
        previous = {**((source.get("summary") or {}).get("layout") or {}), **previous}
        source = by_id[source["parent_id"]]
    source_ext = source["ext"]
    try:
        pdf = svc.file_bytes(source["id"]) if source_ext == "pdf" else to_pdf(svc.file_bytes(source["id"]), source_ext)
        source_pages = len(PdfReader(io.BytesIO(pdf)).pages)
        size = route.get("page_size") or previous.get("size")
        orient = route.get("orientation") or previous.get("orientation")
        per = route.get("pages_per_sheet") or previous.get("per")
        if size or orient or per:
            size, orient, per = size or "A4", orient or "portrait", int(per or 1)
            pdf = relayout(pdf, size, orient, per, frame=source_ext == "pptx" or per > 1)
    except DocumentError as exc:
        return {"build_error": str(exc), **_step("Converter", str(exc), status="error")}

    pages = len(PdfReader(io.BytesIO(pdf)).pages)
    checks = [{"name": "PDF rendered by an office engine (fonts, masters, logos kept)", "passed": True, "detail": ""}]
    if size or orient or per:
        w, h = PAPER_MM[size.upper()]
        want = (round(h), round(w)) if orient == "landscape" else (round(w), round(h))
        sizes = set(page_sizes_mm(pdf))
        checks.append({"name": f"Every page is {size} {orient}", "passed": sizes == {want}, "detail": f"{want[0]}×{want[1]} mm"})
        checks.append({"name": "Every source page included", "passed": pages == math.ceil(source_pages / per),
                       "detail": f"{source_pages} {'slides' if source_ext == 'pptx' else 'pages'} → {pages} sheet(s), {per} per sheet"})
    elif target["ext"] == "pptx":
        slides = (svc.file_analysis(target["id"]).get("summary") or {}).get("slides")
        if slides:
            checks.append({"name": "One page per slide", "passed": slides == pages, "detail": f"{slides} slides → {pages} pages"})
    report = {"passed": all(c["passed"] for c in checks), "score": round(100 * sum(c["passed"] for c in checks) / len(checks)),
              "checks": checks, "warnings": []}
    base = re.sub(r"\.(docx|pptx|xlsx|pdf)$", "", source["filename"], flags=re.I)
    suffix = (f"_{size}" + ("_landscape" if orient == "landscape" else "") + (f"_{per}up" if per and per > 1 else "")) if (size or orient or per) else ""
    summary = {"pages": pages, "layout": {"size": size, "orientation": orient, "per": per} if (size or orient or per) else {}}
    saved = svc.save_output(pdf, "pdf", f"{base}{suffix}.pdf", source["id"], {"file_type": "pdf", "summary": summary}, report, new_version=False)
    layout = f" on {size} {orient} paper{f', {per} per page' if per and per > 1 else ''}" if (size or orient or per) else ""
    return {"output_file": {"ext": "pdf", **saved}, "artifacts": [saved["id"]], "validation": report, "build_error": None,
            "plan": {"mode": "convert", "summary": f"Exported {source['filename']} as a {pages}-page PDF{layout}."},
            **_step("Converter", f"{source['filename']} → PDF, {pages} page(s){layout}")}


# ── 7. responder ──────────────────────────────────────────────────────────

def responder(state: AgentState, config: RunnableConfig) -> Dict[str, Any]:
    route = state.get("route") or {}
    intent = route.get("intent")
    if intent == "error":
        reply = f"⚠️ {route.get('error')} Please try again in a moment."
    elif intent == "clarify":
        reply = route.get("clarifying_question") or "Could you tell me a bit more about what you need?"
    elif intent in ("edit", "generate", "convert"):
        plan = state.get("plan") or {}
        out = state.get("output_file") or {}
        if state.get("no_change"):
            target = state.get("target") or {}
            reply = (f"I didn't change **{target.get('filename', 'the file')}**. {plan.get('summary', '')}\n\n"
                     "Tell me exactly what to change (text, values, rows or slides) and I'll update it with the layout kept.")
        elif plan.get("mode") == "error" or not out.get("id"):
            reason = plan.get("error") or state.get("build_error") or "; ".join(state.get("feedback") or [])
            reply = f"I couldn't produce the file: {reason}"
        else:
            v = state.get("validation") or {}
            verb = {"edit": "Updated", "convert": "Exported"}.get(plan["mode"], "Created")
            reply = f"{verb} **{out['filename']}**. {plan.get('summary', '')}\n\n"
            if (state.get("route") or {}).get("use_images") and plan.get("mode") == "generate":
                captions = {f["id"]: f["caption"] for f in state.get("figures") or []}
                used = [sl["image"] for sl in plan.get("slides") or [] if sl.get("image") in captions]
                if used:
                    reply += f"🖼️ Added {len(used)} figure(s) from your document: " + "; ".join(captions[i] for i in used)[:600] + "\n\n"
                elif not captions:
                    reply += ("🖼️ I couldn't find pictures to extract in the source document (diagrams drawn as vector graphics "
                              "or scanned pages can't be taken out as images).\n\n")
            others = state.get("extra_saved") or []
            designs = [x for x in others if not x["filename"].lower().endswith(".pdf")]
            pdfs = [x for x in others if x["filename"].lower().endswith(".pdf")]
            if designs:
                reply += "Also in other designs: " + ", ".join(f"**{x['filename']}**" for x in designs) + "\n\n"
            if pdfs:
                reply += "PDF version: " + ", ".join(f"**{x['filename']}**" for x in pdfs) + "\n\n"
            reply += f"**Layout preserved: {v.get('score', 100)}%** — " + ", ".join(c["name"] for c in v.get("checks", []) if c["passed"])[:400]
            if v.get("warnings"):
                reply += "\n\n" + "\n".join(f"- ⚠️ {w}" for w in v["warnings"][:5])
            if state.get("feedback"):
                reply += "\n\nNotes: " + "; ".join(state["feedback"])[:400]
    else:
        reply = state.get("answer") or "Done."
    return {"reply": reply, **_step("Responder", "Reply ready")}
