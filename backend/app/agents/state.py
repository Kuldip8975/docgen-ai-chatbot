"""Shared LangGraph state and the structured outputs the agents produce."""
from __future__ import annotations

import operator
from typing import Annotated, Any, Dict, List, Literal, Optional, TypedDict, Union

from pydantic import BaseModel, Field

Intent = Literal["chat", "answer", "summarize", "data", "research", "analyze", "edit", "generate", "convert", "clarify"]


class AgentState(TypedDict, total=False):
    # inputs
    session_id: str
    user_message: str
    history: List[Dict[str, str]]          # previous turns: {"role", "content"}
    files: List[Dict[str, Any]]            # files in the session (summaries, newest last)
    datasets: List[Dict[str, Any]]         # queryable tables (DuckDB/Parquet) in the session
    attachments: List[str]                 # file ids attached to this message
    # supervisor
    route: Dict[str, Any]
    # analyst
    target: Optional[Dict[str, Any]]       # the file being edited / used as template
    outline: str
    layout: str
    # researcher
    sources: List[Dict[str, Any]]
    # planner / writer
    plan: Dict[str, Any]
    answer: str
    # builder / validator
    revisions: int
    build_error: Optional[str]
    output_file: Optional[Dict[str, Any]]
    extra_outputs: List[Dict[str, Any]]    # alternative designs of the same generated deck
    extra_saved: List[Dict[str, Any]]
    themes: List[str]                      # built-in deck themes (no template)
    figures: List[Dict[str, Any]]          # pictures from the source documents (id, page, caption, png)
    no_change: bool                        # an edit plan with no operations
    validation: Optional[Dict[str, Any]]
    feedback: List[str]
    # responder
    reply: str
    artifacts: List[str]
    trace: Annotated[List[Dict[str, Any]], operator.add]


# ── structured outputs ────────────────────────────────────────────────────

class RouteDecision(BaseModel):
    intent: Intent = Field(description="chat: small talk; answer: question about uploaded files or general knowledge; "
                                       "summarize: explain/summarize what a whole file contains; "
                                       "data: needs calculations over tabular datasets (totals, counts, averages, top-N, trends, filters); "
                                       "research: needs fresh information from the web; analyze: describe a file's structure/design; "
                                       "edit: change an existing DOCX/PPTX/XLSX; generate: create a new DOCX/PPTX/XLSX; "
                                       "convert: export an existing DOCX/PPTX/XLSX to PDF; "
                                       "clarify: the request is too ambiguous to act on")
    target_file_id: Optional[str] = Field(default=None, description="id of the file to edit / analyze / use as the design template")
    output_format: Optional[Literal["docx", "pptx", "xlsx", "pdf"]] = Field(default=None, description="format to generate or convert to")
    use_documents: bool = Field(default=False, description="search the session's uploaded files for facts")
    use_web: bool = Field(default=False, description="search the web for facts")
    source_file_ids: List[str] = Field(default_factory=list, description="files whose WHOLE content is the input (summaries, 'make slides/a report from this file')")
    use_data: bool = Field(default=False, description="query the session's datasets with SQL (also for reports/decks built from data)")
    search_query: Optional[str] = Field(default=None, description="standalone search query for RAG/web")
    clarifying_question: Optional[str] = None
    # PDF export options (intent "convert")
    page_size: Optional[Literal["A4", "A3", "Letter", "Legal"]] = Field(default=None, description="paper size for the PDF pages, if the user asked for one")
    orientation: Optional[Literal["portrait", "landscape"]] = Field(default=None, description="paper orientation, if asked")
    pages_per_sheet: Optional[Literal[1, 2, 4]] = Field(default=None, description="slides/pages per sheet (handouts), if asked")
    # generate options
    variants: int = Field(default=1, description="how many alternative designs/versions the user asked for (e.g. 'give me 2 ppts' = 2); max 3")
    use_logos: bool = Field(default=False, description="the user wants the logo(s) of their source document on the slides")
    use_images: bool = Field(default=False, description="the user wants pictures/figures/screenshots from their source document in the deck")


class EditPlan(BaseModel):
    operations: List[Dict[str, Any]] = Field(description="edit operations, applied in order")
    summary: str = Field(description="one or two sentences describing the changes for the user")


class Block(BaseModel):
    type: Literal["title", "subtitle", "heading", "paragraph", "bullet", "numbered", "table", "page_break"]
    text: str = ""
    level: int = 1
    rows: Optional[List[List[str]]] = None


class DocxPlan(BaseModel):
    filename: str = Field(description="short file name without extension")
    blocks: List[Block]
    summary: str


class Bullet(BaseModel):
    text: str
    level: int = 0


class SlideSpec(BaseModel):
    kind: Literal["title", "section", "content", "table", "closing"] = "content"
    title: str
    subtitle: Optional[str] = None
    bullets: List[Union[str, Bullet]] = Field(default_factory=list)
    table: Optional[List[List[str]]] = None
    notes: Optional[str] = None
    image: Optional[str] = Field(default=None, description="id of an available figure (F1, F2...) to show on this slide")


class PptxPlan(BaseModel):
    filename: str
    slides: List[SlideSpec]
    summary: str


class SheetSpec(BaseModel):
    name: str
    title: Optional[str] = None
    headers: List[str]
    rows: List[List[Union[str, int, float, None]]]


class XlsxPlan(BaseModel):
    filename: str
    sheets: List[SheetSpec]
    summary: str


class SQLQuery(BaseModel):
    purpose: str = Field(description="what this query computes, in a few words")
    sql: str = Field(description="one DuckDB SELECT statement over the listed tables")


class SQLPlan(BaseModel):
    queries: List[SQLQuery] = Field(description="1-3 queries that together answer the request")


class Answer(BaseModel):
    answer: str = Field(description="markdown answer; cite sources inline as [S1], [S2]")
