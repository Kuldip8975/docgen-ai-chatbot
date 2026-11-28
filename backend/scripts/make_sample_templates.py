"""Create the sample templates in samples/templates (a fictional brand, "Aurora Sample Co.").

Each template deliberately uses features that naive generators lose: a logo in the
header / on the slide master, custom margins, direct (non-style) formatting,
bordered and shaded tables, footers with page numbers, merged title cells,
formulas, number formats, conditional formatting and frozen panes.

    python scripts/make_sample_templates.py
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.table import Table, TableStyleInfo
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor as PRGB
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Emu, Inches, Pt as PPt

NAVY = (0x1B, 0x2A, 0x4A)
TEAL = (0x0E, 0x9F, 0x9A)
ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "samples" / "templates"


def make_logo(size=(480, 160)) -> bytes:
    img = Image.new("RGBA", size, (255, 255, 255, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((10, 20, 130, 140), fill=TEAL + (255,))
    d.ellipse((50, 20, 170, 140), fill=NAVY + (230,))
    font = ImageFont.load_default(size=54)
    d.text((190, 22), "AURORA", fill=NAVY + (255,), font=font)
    d.text((192, 88), "SAMPLE CO.", fill=TEAL + (255,), font=ImageFont.load_default(size=34))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# ── Word ──────────────────────────────────────────────────────────────────

def _shade(cell, hex_fill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tcPr.append(shd)


def _borders(table, color="1B2A4A", size="8"):
    tblPr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), size if edge in ("top", "bottom") else "4")
        el.set(qn("w:color"), color if edge in ("top", "bottom") else "BFC7D5")
        borders.append(el)
    tblPr.append(borders)


def _page_number(paragraph):
    run = paragraph.add_run()
    for tag, text in (("begin", None), (None, "PAGE"), ("end", None)):
        if tag:
            fld = OxmlElement("w:fldChar")
            fld.set(qn("w:fldCharType"), tag)
            run._r.append(fld)
        else:
            instr = OxmlElement("w:instrText")
            instr.set(qn("xml:space"), "preserve")
            instr.text = text
            run._r.append(instr)
    run.font.size = Pt(9)


def make_docx(logo: bytes) -> bytes:
    doc = Document()
    s = doc.sections[0]
    s.page_width, s.page_height = Cm(21.0), Cm(29.7)
    s.orientation = WD_ORIENT.PORTRAIT
    s.top_margin, s.bottom_margin = Cm(2.2), Cm(2.0)
    s.left_margin, s.right_margin = Cm(2.5), Cm(2.0)
    s.header_distance, s.footer_distance = Cm(1.0), Cm(1.0)

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = RGBColor(0x33, 0x3B, 0x4D)
    for level, size, color in ((1, 16, TEAL), (2, 13, NAVY)):
        h = doc.styles[f"Heading {level}"]
        h.font.name = "Georgia"
        h.font.size = Pt(size)
        h.font.color.rgb = RGBColor(*color)
        h.font.bold = True

    # header: logo left, company line right
    header = s.header
    hp = header.paragraphs[0]
    hp.add_run().add_picture(io.BytesIO(logo), width=Cm(4.2))
    hp.add_run("\t\tAurora Sample Co. · Strategy & Analytics").font.size = Pt(8)
    footer = s.footer
    fp = footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = fp.add_run("Confidential · Aurora Sample Co. · Page ")
    r.font.size = Pt(9)
    r.font.color.rgb = RGBColor(0x7A, 0x84, 0x99)
    _page_number(fp)

    title = doc.add_paragraph()
    tr = title.add_run("Quarterly Business Review")
    tr.font.name, tr.font.size, tr.font.bold = "Georgia", Pt(26), True
    tr.font.color.rgb = RGBColor(*NAVY)
    title.paragraph_format.space_after = Pt(4)
    sub = doc.add_paragraph()
    sr = sub.add_run("Prepared for the leadership team · Q2 2026")
    sr.font.size, sr.font.italic = Pt(11), True
    sr.font.color.rgb = RGBColor(*TEAL)

    doc.add_paragraph("Executive Summary", style="Heading 1")
    p = doc.add_paragraph("Revenue grew steadily across all regions this quarter, driven by the new analytics "
                          "subscription and stronger renewals in the enterprise segment. Operating costs stayed "
                          "within budget while the team expanded into two new cities.")
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    doc.add_paragraph("Key Highlights", style="Heading 2")
    for item in ("Revenue up 18% quarter over quarter", "Customer churn reduced to 3.1%", "Two new regional offices opened"):
        doc.add_paragraph(item, style="List Bullet")
    doc.add_paragraph("Regional Performance", style="Heading 1")
    doc.add_paragraph("The table below summarises revenue and growth by region for the quarter.").alignment = WD_ALIGN_PARAGRAPH.JUSTIFY

    rows = [("Region", "Revenue (₹ lakh)", "Growth"), ("West", "420", "21%"), ("North", "310", "15%"), ("South", "275", "12%")]
    t = doc.add_table(rows=len(rows), cols=3)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    _borders(t)
    for r_i, row in enumerate(rows):
        for c_i, v in enumerate(row):
            cell = t.cell(r_i, c_i)
            cell.text = v
            run = cell.paragraphs[0].runs[0]
            run.font.size = Pt(10)
            if r_i == 0:
                _shade(cell, "1B2A4A")
                run.font.bold = True
                run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            elif r_i % 2 == 0:
                _shade(cell, "EEF3F8")
    doc.add_paragraph()
    doc.add_paragraph("Next Steps", style="Heading 1")
    doc.add_paragraph("Finalise the hiring plan for the analytics team and launch the partner programme in Q3.")

    doc.core_properties.title = "Quarterly Business Review"
    doc.core_properties.author = "Aurora Sample Co."
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ── PowerPoint ────────────────────────────────────────────────────────────

def _style_runs(shape, size, color, bold=False, font="Segoe UI"):
    for p in shape.text_frame.paragraphs:
        for r in p.runs:
            r.font.size = PPt(size)
            r.font.bold = bold
            r.font.name = font
            r.font.color.rgb = PRGB(*color)


def make_pptx(logo: bytes) -> bytes:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    master = prs.slide_masters[0]
    # resize master/layout placeholders for 16:9
    for container in [master] + list(master.slide_layouts):
        for ph in container.placeholders:
            # layouts inherit position from the master unless they define their own <a:xfrm>;
            # scaling inherited values again would stretch them twice
            if container is not master and ph._element.spPr.find(
                    "{http://schemas.openxmlformats.org/drawingml/2006/main}xfrm") is None:
                continue
            left, top, width, height = ph.left, ph.top, ph.width, ph.height
            ph.left, ph.top = int(left * 1.3333), top
            ph.width, ph.height = int(width * 1.3333), height
    # brand bar + logo on the master: every slide inherits them. python-pptx cannot add
    # shapes to a master directly, so build them on a scratch slide and move the XML.
    import copy as _copy

    from pptx.opc.constants import RELATIONSHIP_TYPE as RT

    scratch = prs.slides.add_slide(prs.slide_layouts[6])
    bar = scratch.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, prs.slide_height - Inches(0.35), prs.slide_width, Inches(0.35))
    bar.fill.solid()
    bar.fill.fore_color.rgb = PRGB(*NAVY)
    bar.line.fill.background()
    pic = scratch.shapes.add_picture(io.BytesIO(logo), prs.slide_width - Inches(2.3), Inches(0.25), width=Inches(2.0))
    pic.name = "Aurora Logo"
    image_part = scratch.part.related_part(pic._element.blipFill.blip.rEmbed)
    rid = master.part.relate_to(image_part, RT.IMAGE)
    master_tree = master.shapes._spTree
    master_tree.append(_copy.deepcopy(bar._element))
    pic_xml = _copy.deepcopy(pic._element)
    pic_xml.blipFill.blip.rEmbed = rid
    master_tree.append(pic_xml)
    from app.documents.editor.pptx_tools import delete_slide

    delete_slide(prs, scratch)

    def footer(slide):
        tb = slide.shapes.add_textbox(Inches(0.4), prs.slide_height - Inches(0.33), Inches(6), Inches(0.3))
        tb.text_frame.text = "aurora.example · Confidential"
        _style_runs(tb, 10, (0xFF, 0xFF, 0xFF))

    s = prs.slides.add_slide(prs.slide_layouts[0])
    s.shapes.title.text = "Quarterly Business Review"
    _style_runs(s.shapes.title, 40, NAVY, bold=True, font="Georgia")
    s.placeholders[1].text = "Q2 2026 · Leadership update"
    _style_runs(s.placeholders[1], 20, TEAL)
    accent = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.25), Inches(4.05), Inches(1.6), Inches(0.08))
    accent.fill.solid()
    accent.fill.fore_color.rgb = PRGB(*TEAL)
    accent.line.fill.background()

    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "Executive Summary"
    _style_runs(s.shapes.title, 30, NAVY, bold=True, font="Georgia")
    body = s.placeholders[1].text_frame
    body.text = "Revenue up 18% quarter over quarter"
    for line in ("Churn reduced to 3.1%", "Two new regional offices"):
        body.add_paragraph().text = line
    sub = body.add_paragraph()
    sub.text = "Pune and Jaipur opened in May"
    sub.level = 1
    _style_runs(s.placeholders[1], 20, (0x33, 0x3B, 0x4D))
    footer(s)

    s = prs.slides.add_slide(prs.slide_layouts[5])  # title only
    s.shapes.title.text = "Regional Performance"
    _style_runs(s.shapes.title, 30, NAVY, bold=True, font="Georgia")
    rows = [("Region", "Revenue (₹ lakh)", "Growth"), ("West", "420", "21%"), ("North", "310", "15%"), ("South", "275", "12%")]
    gf = s.shapes.add_table(len(rows), 3, Inches(1.2), Inches(1.9), Inches(10.9), Inches(0.5) * len(rows))
    for r_i, row in enumerate(rows):
        for c_i, v in enumerate(row):
            cell = gf.table.cell(r_i, c_i)
            cell.text = v
            cell.fill.solid()
            cell.fill.fore_color.rgb = PRGB(*NAVY) if r_i == 0 else (PRGB(0xEE, 0xF3, 0xF8) if r_i % 2 == 0 else PRGB(0xFF, 0xFF, 0xFF))
            for p in cell.text_frame.paragraphs:
                for r in p.runs:
                    r.font.size = PPt(16)
                    r.font.name = "Segoe UI"
                    r.font.bold = r_i == 0
                    r.font.color.rgb = PRGB(0xFF, 0xFF, 0xFF) if r_i == 0 else PRGB(0x33, 0x3B, 0x4D)
    footer(s)

    s = prs.slides.add_slide(prs.slide_layouts[2])  # section header
    s.shapes.title.text = "Looking Ahead"
    _style_runs(s.shapes.title, 36, TEAL, bold=True, font="Georgia")
    s.placeholders[1].text = "Priorities for Q3"
    _style_runs(s.placeholders[1], 18, NAVY)

    s = prs.slides.add_slide(prs.slide_layouts[0])
    s.shapes.title.text = "Thank You"
    _style_runs(s.shapes.title, 40, NAVY, bold=True, font="Georgia")
    s.placeholders[1].text = "Questions? hello@aurora.example"
    _style_runs(s.placeholders[1], 18, TEAL)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


# ── Excel ─────────────────────────────────────────────────────────────────

def make_xlsx(logo: bytes) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.merge_cells("A1:E1")
    ws["A1"] = "Aurora Sample Co. — Monthly Sales Report"
    ws["A1"].font = Font(name="Georgia", size=16, bold=True, color="1B2A4A")
    ws["A1"].alignment = Alignment(vertical="center")
    ws.row_dimensions[1].height = 34
    ws["A2"] = "All figures in ₹ · Generated from the CRM export"
    ws["A2"].font = Font(italic=True, size=9, color="7A8499")

    thin = Side(style="thin", color="BFC7D5")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    headers = ["Month", "Region", "Units", "Unit Price", "Revenue"]
    for c, h in enumerate(headers, start=1):
        cell = ws.cell(row=4, column=c, value=h)
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1B2A4A")
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
    data = [("Jan 2026", "West", 120, 2500), ("Feb 2026", "North", 95, 2500), ("Mar 2026", "South", 140, 2400)]
    for r_off, (m, reg, units, price) in enumerate(data):
        r = 5 + r_off
        values = [m, reg, units, price, f"=C{r}*D{r}"]
        for c, v in enumerate(values, start=1):
            cell = ws.cell(row=r, column=c, value=v)
            cell.border = border
            cell.font = Font(name="Calibri", size=11, color="333B4D")
            if c in (4, 5):
                cell.number_format = "₹#,##0"
            if c == 3:
                cell.number_format = "#,##0"
    for col, width in zip("ABCDE", (14, 12, 10, 14, 16)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A5"
    ws.conditional_formatting.add("E5:E7", ColorScaleRule(start_type="min", start_color="FDECEA", end_type="max", end_color="D6F2EF"))
    table = Table(displayName="SalesTable", ref="A4:E7")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleLight9", showRowStripes=True)
    ws.add_table(table)
    img = XLImage(io.BytesIO(logo))
    img.width, img.height = 150, 50
    ws.add_image(img, "G1")
    ws.page_setup.orientation = "landscape"
    ws.sheet_view.showGridLines = False

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def main(out: Path = OUT) -> None:
    out.mkdir(parents=True, exist_ok=True)
    logo = make_logo()
    (out / "aurora_logo.png").write_bytes(logo)
    (out / "company_report_template.docx").write_bytes(make_docx(logo))
    (out / "pitch_deck_template.pptx").write_bytes(make_pptx(logo))
    (out / "sales_report_template.xlsx").write_bytes(make_xlsx(logo))
    print(f"Templates written to {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else OUT)
