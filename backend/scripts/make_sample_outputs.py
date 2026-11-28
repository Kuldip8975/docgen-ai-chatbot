"""Produce samples/outputs from samples/templates with fixed edit plans and content,
plus a layout validation report for each output (samples/outputs/validation_report.json).

These are the same operations the agents produce from chat instructions; fixing them
here makes the samples reproducible without an LLM key.

    python scripts/make_sample_outputs.py
"""
from __future__ import annotations

import json
from pathlib import Path

from app.documents.analyzer import analyze
from app.documents.editor.docx_editor import apply_docx_operations
from app.documents.editor.pptx_editor import apply_pptx_operations
from app.documents.editor.xlsx_editor import apply_xlsx_operations
from app.documents.generator.docx_generator import generate_docx
from app.documents.generator.pptx_generator import generate_pptx
from app.documents.generator.themes import themed_pptx_template
from app.documents.generator.xlsx_generator import generate_xlsx
from app.documents.validator import validate_layout

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "samples" / "templates"
OUTPUTS = ROOT / "samples" / "outputs"

DOCX_EDIT = [
    {"op": "replace_text", "find": "Q2 2026", "replace": "Q3 2026"},
    {"op": "set_text", "target": "p3", "text": "Revenue grew 24% this quarter as enterprise renewals accelerated and the analytics subscription crossed 1,000 customers."},
    {"op": "insert_after", "target": "p7", "texts": ["Net promoter score rose to 62", "Hiring plan approved for 12 roles"]},
    {"op": "set_text", "target": "t0.r1.c1", "text": "465"},
    {"op": "add_table_row", "target": "t0", "values": ["East", "198", "9%"]},
]
DOCX_BLOCKS = [
    {"type": "title", "text": "AI Adoption Strategy 2027"},
    {"type": "subtitle", "text": "Prepared for the board · January 2027"},
    {"type": "heading", "level": 1, "text": "Executive Summary"},
    {"type": "paragraph", "text": "This document outlines how Aurora Sample Co. will adopt generative AI across sales, support and operations over the next twelve months, with clear owners, budgets and success measures."},
    {"type": "heading", "level": 2, "text": "Objectives"},
    {"type": "bullet", "text": "Automate 40% of tier-1 support tickets"},
    {"type": "bullet", "text": "Cut proposal drafting time in half"},
    {"type": "bullet", "text": "Train 200 employees on AI tools"},
    {"type": "heading", "level": 1, "text": "Budget by Quarter"},
    {"type": "table", "rows": [["Quarter", "Budget (₹ lakh)", "Owner", "Status"], ["Q1", "35", "CTO", "Planned"], ["Q2", "50", "COO", "Planned"], ["Q3", "45", "CFO", "Draft"]]},
    {"type": "heading", "level": 1, "text": "Risks"},
    {"type": "paragraph", "text": "Data privacy, model accuracy and change management are the main risks; each has an owner and a mitigation plan reviewed monthly."},
]
PPTX_EDIT = [
    {"op": "replace_text", "find": "Q2 2026", "replace": "Q3 2026"},
    {"op": "set_text", "target": "s2.sh3", "paragraphs": ["Revenue up 24% quarter over quarter", "Churn down to 2.7%", {"text": "Best quarter since launch", "level": 1}, "Three new offices"]},
    {"op": "set_table_cell", "target": "s3.sh3", "row": 1, "col": 1, "text": "465"},
    {"op": "add_slide", "like": 2, "after": 3, "title": "Customer Wins", "bullets": ["Signed 14 enterprise logos", "Expanded 6 existing accounts"]},
    {"op": "set_title", "slide": 4, "text": "What Comes Next"},
]
PPTX_SLIDES = [
    {"kind": "title", "title": "AI Adoption Strategy 2027", "subtitle": "Board update · January 2027"},
    {"kind": "content", "title": "Objectives", "bullets": ["Automate 40% of tier-1 support", {"text": "Starting with billing queries", "level": 1}, "Halve proposal drafting time", "Train 200 staff on AI tools"]},
    {"kind": "table", "title": "Budget by Quarter", "table": [["Quarter", "Budget (₹ lakh)", "Owner", "Status"], ["Q1", "35", "CTO", "Planned"], ["Q2", "50", "COO", "Planned"], ["Q3", "45", "CFO", "Draft"]]},
    {"kind": "section", "title": "Roadmap", "subtitle": "Three phases over 12 months"},
    {"kind": "content", "title": "Risks and Mitigations", "bullets": ["Data privacy: private deployment", "Model accuracy: human review", "Change management: champions network"]},
    {"kind": "closing", "title": "Thank You", "subtitle": "Questions welcome"},
]
XLSX_EDIT = [
    {"op": "append_rows", "sheet": "Sales", "rows": [["Apr 2026", "East", 110, 2600], ["May 2026", "West", "150", "2,550"]]},
    {"op": "set_cell", "sheet": "Sales", "cell": "A1", "value": "Aurora Sample Co. — Sales Report Jan–May"},
]
XLSX_SPEC = {"sheets": [{
    "name": "Budget", "title": "AI Programme Budget 2027",
    "headers": ["Quarter", "Initiative", "Owner", "Budget", "Spent", "Remaining"],
    "rows": [["Q1", "Support bot", "CTO", 3500000, 1200000, "=D5-E5"], ["Q2", "Sales copilot", "COO", 5000000, 0, "=D6-E6"], ["Q3", "Ops analytics", "CFO", 4500000, 0, "=D7-E7"]],
}]}


def main() -> dict:
    OUTPUTS.mkdir(parents=True, exist_ok=True)
    report = {}

    def save(name, template_analysis, data, ext, mode, **extra):
        (OUTPUTS / name).write_bytes(data)
        result = validate_layout(template_analysis, analyze(data, ext), mode)
        report[name] = {"mode": mode, **extra, **result}
        print(f"{name:40s} {mode:9s} layout score {result['score']}%  {'PASS' if result['passed'] else 'CHECK'}")

    docx = (TEMPLATES / "company_report_template.docx").read_bytes()
    a = analyze(docx, "docx")
    out, log = apply_docx_operations(docx, DOCX_EDIT)
    save("edited_company_report.docx", a, out, "docx", "edit", changes=log)
    save("generated_ai_strategy.docx", a, generate_docx(docx, DOCX_BLOCKS), "docx", "generate")

    pptx = (TEMPLATES / "pitch_deck_template.pptx").read_bytes()
    a = analyze(pptx, "pptx")
    out, log = apply_pptx_operations(pptx, PPTX_EDIT)
    save("edited_pitch_deck.pptx", a, out, "pptx", "edit", changes=log)
    save("generated_ai_strategy_deck.pptx", a, generate_pptx(pptx, PPTX_SLIDES), "pptx", "generate")
    # no template: the same content in two built-in themes
    for theme in ("midnight", "ocean"):
        proto = themed_pptx_template(theme)
        save(f"generated_ai_strategy_deck_{theme}_theme.pptx", analyze(proto, "pptx"), generate_pptx(proto, PPTX_SLIDES),
             "pptx", "generate", theme=theme)

    xlsx = (TEMPLATES / "sales_report_template.xlsx").read_bytes()
    a = analyze(xlsx, "xlsx")
    out, log = apply_xlsx_operations(xlsx, XLSX_EDIT)
    save("edited_sales_report.xlsx", a, out, "xlsx", "edit", changes=log)
    save("generated_budget.xlsx", a, generate_xlsx(xlsx, XLSX_SPEC), "xlsx", "generate")

    (OUTPUTS / "validation_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


if __name__ == "__main__":
    main()
