"""Chat API and the LangGraph workflow, end to end, with a scripted LLM."""
from __future__ import annotations

import json

from tests.conftest import as_json


def upload(client, sid, path):
    from app.jobs import drain

    r = client.post(f"/api/sessions/{sid}/files", files=[("files", (path.name, path.read_bytes()))])
    assert r.status_code == 201, r.text
    assert r.json()["files"][0]["status"] == "queued"
    drain()
    f = next(x for x in client.get(f"/api/sessions/{sid}/files").json() if x["id"] == r.json()["files"][0]["id"])
    assert f["status"] == "ready", f
    return f


def send(client, sid, content, attachments=()):
    r = client.post(f"/api/sessions/{sid}/messages", json={"content": content, "attachments": list(attachments), "stream": False})
    assert r.status_code == 200, r.text
    return r.json()


def router(intent, **extra):
    return {"intent": intent, **extra}


def make_responder(route, plan=None, answer="ok"):
    calls = {"planner": 0}

    def respond(system, user):
        if "supervisor of a document assistant" in system:
            return as_json(route)
        if "edit a Word document" in system or "edit a PowerPoint" in system or "edit an Excel" in system \
                or "write a complete" in system or "write a presentation" in system or "build spreadsheet" in system:
            calls["planner"] += 1
            return as_json(plan(calls["planner"], user) if callable(plan) else plan)
        if "design analyst" in system:
            return "The document uses A4 with 2.5 cm left margin."
        return as_json({"answer": answer})

    return respond, calls


def test_session_lifecycle(client):
    sid = client.post("/api/sessions", json={}).json()["id"]
    assert any(s["id"] == sid for s in client.get("/api/sessions").json())
    assert client.patch(f"/api/sessions/{sid}", json={"title": "Budget"}).json()["title"] == "Budget"
    assert client.delete(f"/api/sessions/{sid}").status_code == 204
    assert client.get(f"/api/sessions/{sid}").status_code == 404


def test_upload_validation(client):
    sid = client.post("/api/sessions", json={}).json()["id"]
    r = client.post(f"/api/sessions/{sid}/files", files=[("files", ("../../evil.exe", b"MZ"))])
    assert r.status_code == 400
    r = client.post(f"/api/sessions/{sid}/files", files=[("files", ("fake.docx", b"not a zip"))])
    assert r.status_code == 201
    from app.jobs import drain

    drain()
    bad = client.get(f"/api/sessions/{sid}/files").json()[0]
    assert bad["status"] == "failed" and "Office document" in bad["error"]
    r = client.post(f"/api/sessions/{sid}/messages", json={"content": "hi", "attachments": ["fil_notmine"], "stream": False})
    assert r.status_code == 400


def test_edit_turn_creates_new_version_with_layout_report(client, fake_llm, sample_templates):
    sid = client.post("/api/sessions", json={}).json()["id"]
    f = upload(client, sid, sample_templates / "company_report_template.docx")
    respond, _ = make_responder(router("edit", target_file_id=f["id"]),
                                {"operations": [{"op": "replace_text", "find": "Q2 2026", "replace": "Q3 2026"},
                                                {"op": "set_text", "target": "t0.r1.c1", "text": "480"}],
                                 "summary": "Updated the quarter and West revenue."})
    fake_llm(respond)
    msg = send(client, sid, "Change Q2 to Q3 and West revenue to 480", [f["id"]])
    art = msg["meta"]["artifact_files"][0]
    assert art["filename"] == "company_report_template_v2.docx" and art["version"] == 2 and art["parent_id"] == f["id"]
    assert art["validation"]["passed"] and "Layout preserved: 100%" in msg["content"]
    agents = [s["agent"] for s in msg["meta"]["trace"]]
    assert agents == ["Supervisor", "Document Analyst", "Researcher", "Planner", "File Builder", "Validator", "Responder"]
    detail = client.get(f"/api/files/{art['id']}").json()
    assert "Q3 2026" in json.dumps(detail["analysis"]) and "480" in json.dumps(detail["analysis"])
    dl = client.get(f"/api/files/{art['id']}/download")
    assert dl.status_code == 200 and dl.content[:2] == b"PK"


def test_invalid_plan_is_revised_by_the_planner(client, fake_llm, sample_templates):
    sid = client.post("/api/sessions", json={}).json()["id"]
    f = upload(client, sid, sample_templates / "pitch_deck_template.pptx")

    def plan(n, user):
        if n == 1:  # first attempt targets a shape that does not exist
            return {"operations": [{"op": "set_text", "target": "s9.sh9", "paragraphs": ["x"]}], "summary": "bad"}
        assert "failed validation" in user
        return {"operations": [{"op": "set_title", "slide": 2, "text": "Summary"}], "summary": "Renamed slide 2."}

    respond, calls = make_responder(router("edit", target_file_id=f["id"]), plan)
    fake_llm(respond)
    msg = send(client, sid, "Rename slide 2 to Summary")
    assert calls["planner"] == 2
    assert msg["meta"]["artifact_files"][0]["filename"] == "pitch_deck_template_v2.pptx"
    assert any(s["status"] == "retry" for s in msg["meta"]["trace"] if "status" in s)


def test_generate_with_rag_citations_adds_sources_section(client, fake_llm, sample_templates, tmp_path):
    sid = client.post("/api/sessions", json={}).json()["id"]
    notes = tmp_path / "market_notes.txt"
    notes.write_text("The Indian enterprise AI market reached 4.2 billion dollars in 2026 and grows 31 percent a year.")
    upload(client, sid, notes)
    tpl = upload(client, sid, sample_templates / "company_report_template.docx")
    respond, _ = make_responder(
        router("generate", target_file_id=tpl["id"], output_format="docx", use_documents=True, search_query="enterprise AI market size"),
        {"filename": "AI Market Brief", "summary": "A one-page market brief.",
         "blocks": [{"type": "title", "text": "AI Market Brief"},
                    {"type": "paragraph", "text": "The market reached 4.2 billion dollars in 2026 [S1]."}]})
    fake_llm(respond)
    msg = send(client, sid, "Write a market brief from my notes using the report template")
    art = msg["meta"]["artifact_files"][0]
    assert art["filename"] == "AI_Market_Brief.docx" and art["version"] == 1
    assert msg["meta"]["sources"][0]["title"] == "market_notes.txt"
    analysis = client.get(f"/api/files/{art['id']}").json()["analysis"]
    texts = [b.get("text") for b in analysis["blocks"]]
    assert "The market reached 4.2 billion dollars in 2026 [1]." in texts
    assert "Sources" in texts and any("market_notes.txt" in (t or "") for t in texts)


def test_answer_turn_with_citations(client, fake_llm, tmp_path):
    sid = client.post("/api/sessions", json={}).json()["id"]
    doc = tmp_path / "policy.md"
    doc.write_text("# Leave policy\nEmployees get 24 days of paid leave per year.")
    upload(client, sid, doc)
    respond, _ = make_responder(router("answer", use_documents=True, search_query="paid leave days"), answer="Employees get 24 days [S1].")
    fake_llm(respond)
    msg = send(client, sid, "How many leave days do employees get?")
    assert msg["content"] == "Employees get 24 days [S1]." and msg["meta"]["sources"][0]["id"] == "S1"
    session = client.get(f"/api/sessions/{sid}").json()
    assert [m["role"] for m in session["messages"]] == ["user", "assistant"]


def test_edit_without_file_asks_for_one(client, fake_llm):
    sid = client.post("/api/sessions", json={}).json()["id"]
    respond, _ = make_responder(router("edit"))
    fake_llm(respond)
    msg = send(client, sid, "Fix the typos in my document")
    assert "attach" in msg["content"].lower()


def test_streaming_emits_agent_steps(client, fake_llm):
    sid = client.post("/api/sessions", json={}).json()["id"]
    respond, _ = make_responder(router("chat"), answer="Hello!")
    fake_llm(respond)
    with client.stream("POST", f"/api/sessions/{sid}/messages", json={"content": "hi"}) as r:
        events = [json.loads(line[6:]) for line in r.iter_lines() if line.startswith("data: ")]
    types = [e["type"] for e in events]
    assert types[0] == "user_message" and "step" in types and types[-2:] == ["message", "done"]


def test_convert_turn_exports_pdf_with_page_check(client, fake_llm, sample_templates, monkeypatch):
    import io

    from pypdf import PdfWriter

    from app.documents import convert

    def fake_pdf(data, ext):
        w = PdfWriter()
        for _ in range(5):
            w.add_blank_page(width=960, height=540)
        buf = io.BytesIO()
        w.write(buf)
        return buf.getvalue()

    monkeypatch.setattr(convert, "to_pdf", fake_pdf)
    sid = client.post("/api/sessions", json={}).json()["id"]
    f = upload(client, sid, sample_templates / "pitch_deck_template.pptx")
    respond, _ = make_responder(router("convert", target_file_id=f["id"], output_format="pdf"))
    fake_llm(respond)
    msg = send(client, sid, "can you make a pdf using this ppt", [f["id"]])
    art = msg["meta"]["artifact_files"][0]
    assert art["filename"] == "pitch_deck_template.pdf" and art["ext"] == "pdf" and art["parent_id"] == f["id"]
    assert {"name": "One page per slide", "passed": True, "detail": "5 slides → 5 pages"} in art["validation"]["checks"]
    assert msg["content"].startswith("Exported **pitch_deck_template.pdf**")
    assert client.get(f"/api/files/{art['id']}/download").content[:4] == b"%PDF"


def test_pdf_follow_up_relayouts_pages_to_a4(client, fake_llm, sample_templates, monkeypatch):
    import io

    from pypdf import PdfReader, PdfWriter

    from app.documents import convert

    def slide_pdf(data, ext):
        w = PdfWriter()
        for _ in range(5):
            w.add_blank_page(width=960, height=540)  # 16:9 slides
        buf = io.BytesIO()
        w.write(buf)
        return buf.getvalue()

    monkeypatch.setattr(convert, "to_pdf", slide_pdf)
    sid = client.post("/api/sessions", json={}).json()["id"]
    deck = upload(client, sid, sample_templates / "pitch_deck_template.pptx")
    respond, _ = make_responder(router("convert", target_file_id=deck["id"], output_format="pdf"))
    fake_llm(respond)
    first = send(client, sid, "convert this pptx to pdf", [deck["id"]])["meta"]["artifact_files"][0]

    # the model routes the follow-up as an "edit" of the PDF; it must become a page re-layout
    respond, _ = make_responder(router("edit", target_file_id=first["id"], page_size="A4", pages_per_sheet=2))
    fake_llm(respond)
    msg = send(client, sid, "no, I mean change the pdf pages to A4, 2 slides per page")
    art = msg["meta"]["artifact_files"][0]
    assert art["filename"] == "pitch_deck_template_A4_2up.pdf" and art["parent_id"] == deck["id"]
    names = {c["name"]: c for c in art["validation"]["checks"]}
    assert names["Every page is A4 portrait"]["passed"] and names["Every source page included"]["detail"] == "5 slides → 3 sheet(s), 2 per sheet"
    pdf = PdfReader(io.BytesIO(client.get(f"/api/files/{art['id']}/download").content))
    assert len(pdf.pages) == 3 and round(float(pdf.pages[0].mediabox.width) / (72 / 25.4)) == 210


def test_whole_document_summary_is_used_and_cached(client, fake_llm, tmp_path):
    report = tmp_path / "report.md"
    report.write_text("# Project Atlas\n\n" + "\n\n".join(f"## Chapter {i}\nChapter {i} explains topic {i} in depth." for i in range(1, 30)))
    sid = client.post("/api/sessions", json={}).json()["id"]
    f = upload(client, sid, report)
    calls = {"notes": 0}

    def respond(system, user):
        if "supervisor of a document assistant" in system:
            return as_json(router("summarize"))
        if "structured study notes" in system or "Summarise this part" in system:
            calls["notes"] += 1
            return "# Project Atlas\nNotes covering chapters 1-29."
        return as_json({"answer": "Project Atlas has 29 chapters (S1, S2)."})

    fake_llm(respond)
    msg = send(client, sid, "what is in this file? explain in English and Marathi", [f["id"]])
    assert msg["meta"]["intent"] == "summarize"
    assert any(s["type"] == "summary" and s["title"] == "report.md" for s in msg["meta"]["sources"])
    assert "[S1][S2]" in msg["content"]  # grouped citations normalised
    first = calls["notes"]
    send(client, sid, "summarise it again", [f["id"]])
    assert calls["notes"] == first  # notes are cached on the file


def test_design_question_routes_to_layout_analysis(client, fake_llm, sample_templates):
    sid = client.post("/api/sessions", json={}).json()["id"]
    f = upload(client, sid, sample_templates / "company_report_template.docx")
    respond, _ = make_responder(router("answer"))
    fake_llm(respond)
    msg = send(client, sid, "what are the fonts and page size of this document?", [f["id"]])
    assert msg["meta"]["intent"] == "analyze"


def _docx_with_logo(path):
    import io

    from docx import Document
    from docx.shared import Inches
    from PIL import Image

    logo = io.BytesIO()
    Image.new("RGB", (300, 120), (20, 60, 140)).save(logo, "PNG")
    logo.seek(0)
    doc = Document()
    doc.add_picture(logo, width=Inches(2))
    doc.add_heading("Project Atlas", 0)
    doc.add_paragraph("Atlas is a placement portal for colleges. It matches students to recruitment drives.")
    doc.save(path)
    return path


def _deck_respond(route):
    def respond(system, user):
        if "supervisor of a document assistant" in system:
            return as_json(route)
        if "write a presentation" in system:
            return as_json({"filename": "Atlas Deck Design 1", "summary": "A short deck.", "slides": [
                {"kind": "title", "title": "Project Atlas", "subtitle": "Placement portal"},
                {"kind": "content", "title": "Overview", "bullets": ["Matches students to drives [S1]", {"text": "Role-based", "level": 1}]},
                {"kind": "closing", "title": "Thank You"}]})
        if "structured study notes" in system or "Summarise this part" in system:
            return "# Project Atlas\nA placement portal."
        return as_json({"answer": "ok"})
    return respond


def test_deck_without_template_uses_themes_variants_and_source_logo(client, fake_llm, tmp_path):
    from io import BytesIO

    from pptx import Presentation

    sid = client.post("/api/sessions", json={}).json()["id"]
    src = upload(client, sid, _docx_with_logo(tmp_path / "atlas_report.docx"))
    fake_llm(_deck_respond(router("generate", output_format="pptx", source_file_ids=[src["id"]])))
    msg = send(client, sid, "make 2 stylish ppts from this report with the college logo", [src["id"]])
    arts = msg["meta"]["artifact_files"]
    from app.documents.generator.themes import THEMES

    labels = [t["label"].replace(" ", "_") for t in THEMES.values()]
    assert len(arts) == 2 and len({a["filename"] for a in arts}) == 2
    assert all(a["filename"].startswith("Atlas_Deck_") and sum(l in a["filename"] for l in labels) == 1 for a in arts)
    assert not any("Design" in a["filename"] for a in arts)  # "Design 1" from the model is dropped; the theme names the file
    data = client.get(f"/api/files/{arts[0]['id']}/download").content
    prs = Presentation(BytesIO(data))
    assert prs.slide_width > prs.slide_height * 1.7  # 16:9 theme, not the 4:3 blank default
    for slide in prs.slides:
        assert any(s.name == "Logo" for s in slide.shapes), "logo from the source document on every slide"
    assert slide.background.fill.type is not None  # themed background

    # "make it more stylish" on our own deck is a re-design, not a no-op edit
    fake_llm(_deck_respond(router("edit", target_file_id=arts[0]["id"])))
    msg = send(client, sid, "this is too plain, make it more stylish")
    assert msg["meta"]["intent"] == "generate"
    assert len(msg["meta"]["artifact_files"]) == 1


def test_edit_without_operations_reports_no_change(client, fake_llm, sample_templates):
    sid = client.post("/api/sessions", json={}).json()["id"]
    tpl = upload(client, sid, sample_templates / "pitch_deck_template.pptx")
    respond, _ = make_responder(router("edit", target_file_id=tpl["id"]), {"operations": [], "summary": "Try Montserrat fonts."})
    fake_llm(respond)
    msg = send(client, sid, "suggest better fonts for this deck", [tpl["id"]])
    assert "didn't change" in msg["content"] and not msg["meta"]["artifacts"]


def test_deck_shows_figures_from_the_source_document(client, fake_llm, tmp_path):
    import io
    from io import BytesIO

    from docx import Document
    from docx.shared import Inches
    from PIL import Image
    from pptx import Presentation

    def png(size, color):
        buf = io.BytesIO()
        Image.new("RGB", size, color).save(buf, "PNG")
        buf.seek(0)
        return buf

    doc = Document()
    doc.add_picture(png((300, 120), (20, 60, 140)), width=Inches(2))      # cover logo
    doc.add_heading("Project Atlas", 0)
    doc.add_paragraph("Atlas has a dashboard for placement officers.")
    doc.add_picture(png((900, 500), (200, 80, 40)), width=Inches(5))      # a screenshot
    path = tmp_path / "atlas_with_figure.docx"
    doc.save(path)

    sid = client.post("/api/sessions", json={}).json()["id"]
    src = upload(client, sid, path)
    seen = {}

    def respond(system, user):
        if "supervisor of a document assistant" in system:
            return as_json(router("generate", output_format="pptx", source_file_ids=[src["id"]]))
        if "write a presentation" in system:
            seen["prompt"] = user
            return as_json({"filename": "Atlas", "summary": "Deck.", "slides": [
                {"kind": "title", "title": "Atlas"},
                {"kind": "content", "title": "Dashboard", "bullets": ["Officers see every drive"], "image": "F1"},
                {"kind": "content", "title": "Full screen", "bullets": [], "image": "F1"}]})
        if "structured study notes" in system or "Summarise this part" in system:
            return "# Atlas"
        return as_json({"answer": "ok"})

    fake_llm(respond)
    msg = send(client, sid, "make a ppt from this report and add the images", [src["id"]])
    assert "F1" in seen["prompt"] and "Added 2 figure(s)" in msg["content"]
    data = client.get(f"/api/files/{msg['meta']['artifact_files'][0]['id']}/download").content
    slides = list(Presentation(BytesIO(data)).slides)
    assert [sum(sh.name == "Figure" for sh in s.shapes) for s in slides] == [0, 1, 1]


def test_write_a_brief_with_research_creates_a_file_not_a_chat_answer(client, fake_llm, sample_templates):
    sid = client.post("/api/sessions", json={}).json()["id"]
    tpl = upload(client, sid, sample_templates / "company_report_template.docx")
    respond, calls = make_responder(router("research", search_query="enterprise AI trends"),
                                    {"filename": "AI Brief", "summary": "Brief.", "blocks": [{"type": "title", "text": "AI Brief"}]})
    fake_llm(respond)
    msg = send(client, sid, "Research the latest AI trends and write a one-page brief using this report template", [tpl["id"]])
    assert msg["meta"]["intent"] == "generate" and calls["planner"] == 1
    assert msg["meta"]["artifact_files"][0]["filename"] == "AI_Brief.docx"


def test_create_request_detection_ignores_questions():
    from app.agents.nodes import _CREATE_Q

    for text in ["write a one-page brief using this template", "make 2 ppts", "create a Q1 budget sheet", "ek report banav"]:
        assert _CREATE_Q.search(text), text
    for text in ["how did the company make profits in the report?", "what is in this report", "write the summary of the report"]:
        assert not _CREATE_Q.search(text), text


def test_editing_text_inside_a_pdf_is_declined_honestly_not_faked(client, fake_llm, tmp_path):
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=595, height=842)
    path = tmp_path / "policy.pdf"
    with open(path, "wb") as fh:
        w.write(fh)
    sid = client.post("/api/sessions", json={}).json()["id"]
    pdf = upload(client, sid, path)
    for route in (router("edit", target_file_id=pdf["id"]), router("convert", target_file_id=pdf["id"], page_size="Letter")):
        respond, _ = make_responder(route)
        fake_llm(respond)
        msg = send(client, sid, "change the title on page 1 to Annual Policy 2027", [pdf["id"]])
        assert msg["meta"]["intent"] == "clarify" and not msg["meta"]["artifacts"]  # no identical copy passed off as an edit
        assert "can't be edited in place" in msg["content"] and "original file" in msg["content"]


def test_new_pdf_report_is_written_as_word_and_exported(client, fake_llm, monkeypatch):
    import app.documents.convert as convert
    from pypdf import PdfWriter

    def fake_pdf(data, ext):
        import io

        w = PdfWriter()
        w.add_blank_page(width=595, height=842)
        buf = io.BytesIO()
        w.write(buf)
        return buf.getvalue()

    monkeypatch.setattr(convert, "to_pdf", fake_pdf)
    sid = client.post("/api/sessions", json={}).json()["id"]
    respond, _ = make_responder(router("generate", output_format="pdf"),
                                {"filename": "Leave Policy", "summary": "Policy.", "blocks": [{"type": "title", "text": "Leave Policy"}]})
    fake_llm(respond)
    msg = send(client, sid, "make a PDF report about our leave policy")
    names = [a["filename"] for a in msg["meta"]["artifact_files"]]
    assert names == ["Leave_Policy.docx", "Leave_Policy.pdf"] and "PDF version" in msg["content"]


def test_generate_pdf_on_an_attached_pdf_is_treated_as_an_edit_request(client, fake_llm, tmp_path):
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=595, height=842)
    path = tmp_path / "report.pdf"
    with open(path, "wb") as fh:
        w.write(fh)
    sid = client.post("/api/sessions", json={}).json()["id"]
    pdf = upload(client, sid, path)
    respond, calls = make_responder(router("generate", output_format="pdf"))
    fake_llm(respond)
    msg = send(client, sid, 'mala hi pdf edit karun de: title "PlaceNext 2.0" kar', [pdf["id"]])
    assert msg["meta"]["intent"] == "clarify" and calls["planner"] == 0 and "can't be edited in place" in msg["content"]


def test_pdf_edit_request_gets_the_same_honest_answer_whatever_the_model_picks(client, fake_llm, tmp_path):
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=595, height=842)
    path = tmp_path / "notes.pdf"
    with open(path, "wb") as fh:
        w.write(fh)
    sid = client.post("/api/sessions", json={}).json()["id"]
    pdf = upload(client, sid, path)
    for intent in ("answer", "chat"):
        respond, _ = make_responder(router(intent))
        fake_llm(respond)
        msg = send(client, sid, "edit this pdf and fix the spelling mistakes", [pdf["id"]])
        assert msg["meta"]["intent"] == "clarify" and "can't be edited in place" in msg["content"]
    respond, _ = make_responder(router("answer"), answer="It is about notes.")
    fake_llm(respond)
    assert send(client, sid, "what is this pdf about?", [pdf["id"]])["meta"]["intent"] != "clarify"


def test_factual_question_without_files_is_researched_not_bounced(client, fake_llm, monkeypatch):
    from app.agents import nodes

    queries = []
    monkeypatch.setattr(nodes, "web_search", lambda q: queries.append(q) or [
        {"type": "web", "title": "Profile", "url": "https://example.com/p", "text": "Asha Rao, Branch Head, Pune."}])
    sid = client.post("/api/sessions", json={}).json()["id"]
    respond, _ = make_responder(router("clarify", clarifying_question="Who do you mean?"), answer="Asha Rao heads it [S1].")
    fake_llm(respond)
    msg = send(client, sid, "who is main head in pune office in acme surveyors")
    assert msg["meta"]["intent"] == "research" and queries and msg["meta"]["sources"][0]["url"] == "https://example.com/p"
    # a real request for more detail (no question) is still allowed to ask back
    assert send(client, sid, "do the thing")["meta"]["intent"] == "clarify"


def test_slow_web_search_falls_back_quickly(monkeypatch):
    import sys
    import types

    from app.core.config import settings
    from app.tools import web_search as ws

    calls = []

    class Client:
        def __init__(self, api_key):
            pass

        def search(self, query, **kw):
            calls.append((kw["search_depth"], kw["timeout"]))
            if kw["search_depth"] == "advanced":
                raise TimeoutError("Request timed out")
            return {"results": [{"title": "t", "url": "https://x.test", "content": "c"}]}

    monkeypatch.setitem(sys.modules, "tavily", types.SimpleNamespace(TavilyClient=Client))
    monkeypatch.setattr(settings, "tavily_api_key", "test-key")
    assert ws.web_search("q")[0]["url"] == "https://x.test"
    assert calls == [("advanced", 20), ("basic", 10)]


def test_pictures_are_only_added_when_the_user_asks(client, fake_llm, tmp_path):
    sid = client.post("/api/sessions", json={}).json()["id"]
    src = upload(client, sid, _docx_with_logo(tmp_path / "atlas_report.docx"))
    # the routing model sets use_images on its own; the user never asked for pictures
    fake_llm(_deck_respond(router("generate", output_format="pptx", source_file_ids=[src["id"]], use_images=True)))
    msg = send(client, sid, "make a stylish presentation from this report", [src["id"]])
    assert msg["meta"]["artifact_files"] and "picture" not in msg["content"].lower()
