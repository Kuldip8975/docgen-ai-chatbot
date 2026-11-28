"""Document engine: analysis, layout-preserving edits, template generation, validation."""
from __future__ import annotations

import pytest

from app.documents.analyzer import analyze, outline_for_llm
from app.documents.common import DocumentError, check_ooxml_package
from app.documents.editor.docx_editor import apply_docx_operations
from app.documents.editor.pptx_editor import apply_pptx_operations
from app.documents.editor.text_runs import replace_in_runs
from app.documents.editor.xlsx_editor import apply_xlsx_operations
from app.documents.generator.docx_generator import generate_docx
from app.documents.generator.pptx_generator import generate_pptx
from app.documents.generator.xlsx_generator import generate_xlsx
from app.documents.validator import validate_layout
from scripts import make_sample_outputs as samples


def read(templates, name):
    return (templates / name).read_bytes()


class Run:
    def __init__(self, text):
        self.text = text


def test_replace_across_runs_keeps_first_run_and_others():
    runs = [Run("Revenue in Q"), Run("2 20"), Run("26 grew")]
    assert replace_in_runs(runs, "Q2 2026", "Q3 2026") == 1
    assert [r.text for r in runs] == ["Revenue in Q3 2026", "", " grew"]


def test_docx_analysis_finds_layout_details(sample_templates):
    a = analyze(read(sample_templates, "company_report_template.docx"), "docx")
    s = a["page_setup"][0]
    assert (s["page_width_cm"], s["page_height_cm"]) == (21.0, 29.7)
    assert s["margins_cm"]["left"] == 2.5 and s["margins_cm"]["top"] == 2.2
    assert a["summary"]["has_logo"] and a["summary"]["has_header"] and a["summary"]["has_footer"]
    table = next(b for b in a["blocks"] if b["type"] == "table")
    assert table["header_shading"] == "1B2A4A" and table["borders"]["top"]["color"] == "1B2A4A"
    assert "c1=420" in outline_for_llm(a)


def test_pptx_analysis_finds_master_logo_and_layouts(sample_templates):
    a = analyze(read(sample_templates, "pitch_deck_template.pptx"), "pptx")
    assert a["summary"]["slides"] == 5
    assert any(p["slide"] == "master" for p in a["pictures"])
    assert "Title and Content" in [l["name"] for l in a["masters"][0]["layouts"]]


def test_xlsx_analysis_finds_formatting(sample_templates):
    sheet = analyze(read(sample_templates, "sales_report_template.xlsx"), "xlsx")["sheets"][0]
    assert sheet["header_row"] == 4 and sheet["freeze_panes"] == "A5"
    assert sheet["header_style"]["fill"] == "#1B2A4A"
    assert sheet["merged_cells"] == ["A1:E1"] and sheet["formula_count"] == 3


def test_docx_edit_preserves_layout(sample_templates):
    data = read(sample_templates, "company_report_template.docx")
    out, log = apply_docx_operations(data, samples.DOCX_EDIT)
    after = analyze(out, "docx")
    report = validate_layout(analyze(data, "docx"), after, "edit")
    assert report["passed"], report
    texts = [b.get("text") for b in after["blocks"]]
    assert "Net promoter score rose to 62" in texts
    new_bullet = next(b for b in after["blocks"] if b.get("text") == "Net promoter score rose to 62")
    assert new_bullet["is_list"] and new_bullet["style"] == "List Bullet"
    table = next(b for b in after["blocks"] if b["type"] == "table")
    assert table["rows"] == 5 and table["preview"][1][1] == "465"


def test_docx_unknown_target_is_rejected(sample_templates):
    with pytest.raises(DocumentError):
        apply_docx_operations(read(sample_templates, "company_report_template.docx"), [{"op": "set_text", "target": "p999", "text": "x"}])


def test_docx_generation_uses_template_design(sample_templates):
    data = read(sample_templates, "company_report_template.docx")
    out = generate_docx(data, samples.DOCX_BLOCKS)
    after = analyze(out, "docx")
    assert validate_layout(analyze(data, "docx"), after, "generate")["passed"]
    title = after["blocks"][0]
    assert title["text"] == "AI Adoption Strategy 2027" and title["first_run_font"]["name"] == "Georgia" and title["first_run_font"]["size_pt"] == 26
    assert "Quarterly Business Review" not in str(after["blocks"])  # old body removed


def test_pptx_edit_and_duplicate_slide_keep_design(sample_templates):
    data = read(sample_templates, "pitch_deck_template.pptx")
    out, _ = apply_pptx_operations(data, samples.PPTX_EDIT)
    after = analyze(out, "pptx")
    assert validate_layout(analyze(data, "pptx"), after, "edit")["passed"]
    assert after["summary"]["slides"] == 6
    wins = after["slides"][3]
    assert wins["title"] == "Customer Wins"
    assert any(sh["kind"] == "text_box" and "Confidential" in str(sh.get("paragraphs")) for sh in wins["shapes"])  # footer copied
    bullets = next(sh for sh in after["slides"][1]["shapes"] if sh["kind"].startswith("placeholder:object"))["paragraphs"]
    assert [p["level"] for p in bullets] == [0, 0, 1, 0]


def test_pptx_generation(sample_templates):
    data = read(sample_templates, "pitch_deck_template.pptx")
    after = analyze(generate_pptx(data, samples.PPTX_SLIDES), "pptx")
    assert validate_layout(analyze(data, "pptx"), after, "generate")["passed"]
    assert [s["title"] for s in after["slides"]][0] == "AI Adoption Strategy 2027"
    assert after["summary"]["slides"] == len(samples.PPTX_SLIDES)
    table = next(sh for s in after["slides"] for sh in s["shapes"] if "table" in sh)
    assert table["table"]["cols"] == 4 and table["table"]["rows"] == 4


def test_xlsx_append_copies_style_and_formulas(sample_templates):
    data = read(sample_templates, "sales_report_template.xlsx")
    out, _ = apply_xlsx_operations(data, samples.XLSX_EDIT)
    sheet = analyze(out, "xlsx")["sheets"][0]
    assert sheet["preview"][8][:5] == ["May 2026", "West", "150", "2550", "=C9*D9"]
    assert sheet["tables"][0]["ref"] == "A4:E9"
    assert sheet["conditional_formatting"][0]["range"] == "E5:E9"


def test_xlsx_generation(sample_templates):
    data = read(sample_templates, "sales_report_template.xlsx")
    after = analyze(generate_xlsx(data, samples.XLSX_SPEC), "xlsx")
    s = after["sheets"][0]
    assert s["name"] == "Budget" and s["headers"][:6] == ["Quarter", "Initiative", "Owner", "Budget", "Spent", "Remaining"]
    assert s["header_style"]["fill"] == "#1B2A4A"
    assert validate_layout(analyze(data, "xlsx"), after, "generate")["passed"]


def test_rejects_macro_packages_and_non_office_files():
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<x/>")
        z.writestr("word/vbaProject.bin", b"macro")
    with pytest.raises(DocumentError):
        check_ooxml_package(buf.getvalue())
    with pytest.raises(DocumentError):
        check_ooxml_package(b"not a zip")


def test_pptx_add_paragraphs_keeps_existing_levels(sample_templates):
    data = read(sample_templates, "pitch_deck_template.pptx")
    out, _ = apply_pptx_operations(data, [
        {"op": "replace_text", "find": "18%", "replace": "27%"},
        {"op": "add_paragraphs", "target": "s2.sh3", "paragraphs": ["Launched AI assistant"]},
    ])
    body = next(sh for sh in analyze(out, "pptx")["slides"][1]["shapes"] if sh["kind"].startswith("placeholder:object"))
    assert [(p["text"], p["level"]) for p in body["paragraphs"]] == [
        ("Revenue up 27% quarter over quarter", 0), ("Churn reduced to 3.1%", 0), ("Two new regional offices", 0),
        ("Pune and Jaipur opened in May", 1), ("Launched AI assistant", 0)]


def test_long_documents_get_a_focused_outline(tmp_path):
    from docx import Document
    from pptx import Presentation

    doc = Document()
    for chapter in range(1, 121):
        doc.add_paragraph(f"Chapter {chapter}: Topic {chapter}", style="Heading 1")
        for k in range(4):
            doc.add_paragraph(f"Paragraph {k} of chapter {chapter} discussing ordinary matters in some detail for the reader.")
    doc.paragraphs[-3].text = "The warranty period for hydraulic pumps is 18 months from delivery."
    path = tmp_path / "manual.docx"
    doc.save(path)
    a = analyze(path, "docx")
    assert a["summary"]["paragraphs"] == 600
    outline = outline_for_llm(a, focus="Change the warranty period for hydraulic pumps to 24 months")
    assert len(outline) <= 6500 and "hydraulic pumps is 18 months" in outline
    assert "Chapter 120" in outline and "omitted" in outline

    prs = Presentation()
    for n in range(1, 151):
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = f"Slide topic {n}"
        s.placeholders[1].text = f"Point about item {n}"
    path = tmp_path / "big.pptx"
    prs.save(path)
    outline = outline_for_llm(analyze(path, "pptx"), focus="On slide 137 change the point to say Q4")
    assert "Slide 137 (layout" in outline and "Point about item 137" in outline


def test_documents_with_linked_local_or_remote_content_are_rejected(sample_templates):
    import io
    import zipfile

    import pytest

    from app.documents.common import DocumentError, check_ooxml_package

    src = (sample_templates / "company_report_template.docx").read_bytes()
    check_ooxml_package(src)  # embedded content and hyperlinks are fine

    def with_rel(rel: str) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(src)) as zin, zipfile.ZipFile(out, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "word/_rels/document.xml.rels":
                    data = data.replace(b"</Relationships>", rel.encode() + b"</Relationships>")
                zout.writestr(item, data)
        return out.getvalue()

    image = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
    link = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
    for target in ("file:///etc/passwd", "http://169.254.169.254/latest/meta-data/"):
        with pytest.raises(DocumentError):
            check_ooxml_package(with_rel(f'<Relationship Id="rIdX" Type="{image}" Target="{target}" TargetMode="External"/>'))
    check_ooxml_package(with_rel(f'<Relationship Id="rIdY" Type="{link}" Target="https://example.com" TargetMode="External"/>'))


def test_security_headers_on_the_app_shell(client):
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"


def test_proxy_secret_locks_the_api_to_the_cloudflare_proxy(client, monkeypatch):
    from app import api
    from app.core.config import settings

    monkeypatch.setattr(settings, "proxy_secret", "s3cret-value")
    assert client.get("/api/health").status_code == 200  # platform health checks still work
    assert client.get("/api/sessions").status_code == 404  # direct calls to the backend URL are refused
    assert client.get("/api/sessions", headers={"x-proxy-secret": "wrong"}).status_code == 404
    ok = {"x-proxy-secret": "s3cret-value", "x-forwarded-for": "203.0.113.7"}
    assert client.get("/api/sessions", headers=ok).status_code in (200, 401)
    client.post("/api/auth/login", json={"email": "a@b.co", "password": "wrong-password"}, headers=ok)
    assert "auth:203.0.113.7" in api._hits  # the sign-in rate limit counts the real visitor, not the proxy
    # behind Caddy, X-Forwarded-For is rewritten; the proxy's own visitor header wins
    client.post("/api/auth/login", json={"email": "a@b.co", "password": "wrong-password"},
                headers={**ok, "x-forwarded-for": "10.0.0.5", "x-visitor-ip": "198.51.100.9"})
    assert "auth:198.51.100.9" in api._hits


def test_insert_rows_above_totals_keeps_the_workbook_consistent():
    import io
    from pathlib import Path

    from openpyxl import load_workbook

    from app.documents.editor.xlsx_editor import apply_xlsx_operations
    from app.documents.editor.xlsx_insert import shift_formula

    assert shift_formula("=SUM(C4:C6)", 7, 1) == "=SUM(C4:C7)"          # range ending right above grows
    assert shift_formula("=C8*2+$D$9", 7, 2) == "=C10*2+$D$11"            # refs below move
    assert shift_formula('=IF(A1="C9",LOG10(B3),Other!C9)', 7, 1) == '=IF(A1="C9",LOG10(B3),Other!C9)'  # strings, functions, other sheets

    src = (Path(__file__).parent / "fixtures" / "budget_with_totals.xlsx").read_bytes()
    data, log = apply_xlsx_operations(src, [{"op": "insert_rows", "sheet": "Budget", "before": 7,
                                             "rows": [["Support", "Kiran", 60000, 65000, None]]}])
    wb = load_workbook(io.BytesIO(data))
    ws = wb["Budget"]
    assert [ws.cell(7, c).value for c in range(1, 6)] == ["Support", "Kiran", 60000, 65000, "=C7+D7"]
    assert ws["A8"].value == "Total" and ws["E8"].value == "=SUM(E4:E7)" and ws["A8"].font.bold
    assert not ws["A7"].font.bold and ws["C7"].number_format == ws["C6"].number_format  # styled like the data row
    assert "A1:E1" in [str(m) for m in ws.merged_cells.ranges]
    assert wb.defined_names["BudgetTotals"].attr_text == "Budget!$E$4:$E$7"
    assert any("B4:B21" in str(dv.sqref) for dv in ws.data_validations.dataValidation)
    assert any("E4:E7" in str(r.sqref) for r in ws.conditional_formatting)
    assert len(ws._charts) == 1 and "$E$4:$E$7" in ws._charts[0].series[0].val.numRef.f
    assert "Notes" in wb.sheetnames


def test_file_lost_from_a_temporary_disk_gives_a_clear_message(client, sample_templates):
    from app.jobs import drain
    from app.storage import storage

    sid = client.post("/api/sessions", json={}).json()["id"]
    path = sample_templates / "company_report_template.docx"
    fid = client.post(f"/api/sessions/{sid}/files", files=[("files", (path.name, path.read_bytes()))]).json()["files"][0]["id"]
    drain()
    assert client.get(f"/api/files/{fid}/download").status_code == 200
    key = next(f for f in client.get(f"/api/sessions/{sid}/files").json() if f["id"] == fid)
    from app.db import SessionLocal
    from app.models import FileAsset
    with SessionLocal() as db:
        storage.path(db.get(FileAsset, fid).storage_key).unlink()
    r = client.get(f"/api/files/{fid}/download")
    assert r.status_code == 410 and "upload or generate it again" in r.json()["detail"] and key


def test_json_from_the_model_keeps_the_first_object_when_extra_data_follows():
    import pytest

    from app.llm import extract_json

    assert extract_json('{"slides": [{"title": "A"}]}\n{"slides": []}') == {"slides": [{"title": "A"}]}
    assert extract_json('```json\n{"a": 1}}\n```') == {"a": 1}
    assert extract_json('Here you go: {"a": {"b": 2}} hope it helps') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        extract_json('{"a": 1,,}')


def test_requested_slide_count_is_respected_including_the_sources_slide():
    from app.agents.nodes import _fit_slide_count

    slides = [{"kind": "title", "title": "T"}] + [{"kind": "content", "title": f"C{i}", "bullets": [f"x [S{i % 2 + 1}]"]} for i in range(6)] \
        + [{"kind": "closing", "title": "Thanks"}]
    plan = {"slides": slides}
    sources = [{"id": "S1"}, {"id": "S2"}]
    out = _fit_slide_count(plan, "Make a stylish 6-slide presentation", sources)["slides"]
    assert len(out) == 5 and out[0]["kind"] == "title" and out[-1]["kind"] == "closing"  # + 1 sources slide = 6
    assert _fit_slide_count(plan, "make a presentation", sources) is plan  # no count asked: unchanged
    assert len(_fit_slide_count(plan, "a 10 slide deck", sources)["slides"]) == 8  # fewer than asked: unchanged
    assert _fit_slide_count(plan, "PDF with 2 slides per page", sources) is plan  # a layout request, not a count


def test_output_filenames_drop_any_extension_the_model_adds():
    from app.agents.nodes import _output_name

    for given, expected in (("AI brief.json", "AI_brief.pptx"), ("Deck.pptx", "Deck.pptx"), ("Report v2.final", "Report_v2.pptx"),
                            ("Market 2026", "Market_2026.pptx")):
        assert _output_name({}, {"mode": "generate", "ext": "pptx", "filename": given}) == expected
