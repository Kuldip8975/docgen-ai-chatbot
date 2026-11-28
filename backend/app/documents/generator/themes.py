"""Built-in deck designs for "make a presentation" requests that come without a template.

Each theme is built once (in memory, cached) as a small prototype deck: a title slide,
a section slide, a content slide, a table slide and a closing slide, all 16:9 with
backgrounds, accent shapes and styled text. `generate_pptx` then fills it exactly like
an uploaded template, so themed decks go through the same layout-preserving path.

`add_logos` places brand images (e.g. a college or company logo taken from the source
PDF) on every slide: larger on the title/closing slides, small in the corner elsewhere.
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
from functools import lru_cache
from typing import Dict, List, Optional

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt

logger = logging.getLogger(__name__)

THEMES: Dict[str, Dict[str, str]] = {
    "midnight": {"label": "Midnight Gold", "dark": "0F172A", "accent": "F5B700", "accent2": "1E293B",
                 "light": "F8FAFC", "text": "1F2937", "muted": "64748B", "head": "Georgia", "body": "Segoe UI", "style": "band"},
    "ocean": {"label": "Ocean Blue", "dark": "0B3C5D", "accent": "1FB6FF", "accent2": "328CC1",
              "light": "F3F8FC", "text": "16324F", "muted": "5B7083", "head": "Century Gothic", "body": "Segoe UI", "style": "stripe"},
    "emerald": {"label": "Emerald Modern", "dark": "064E3B", "accent": "34D399", "accent2": "047857",
                "light": "F0FDF4", "text": "1F2937", "muted": "4B5563", "head": "Trebuchet MS", "body": "Segoe UI", "style": "band"},
    "coral": {"label": "Sunset Coral", "dark": "2B2D42", "accent": "FF6B6B", "accent2": "FFB86B",
              "light": "FFF8F3", "text": "2B2D42", "muted": "6B6E80", "head": "Calibri Light", "body": "Calibri", "style": "stripe"},
    "royal": {"label": "Royal Purple", "dark": "2E1065", "accent": "A78BFA", "accent2": "5B21B6",
              "light": "FAF5FF", "text": "1E1B4B", "muted": "6B7280", "head": "Palatino Linotype", "body": "Segoe UI", "style": "band"},
}
KEYWORDS = {"midnight": ("dark", "black", "gold", "night", "navy"), "ocean": ("blue", "ocean", "sky", "corporate"),
            "emerald": ("green", "emerald", "nature", "eco"), "coral": ("orange", "coral", "warm", "sunset", "red"),
            "royal": ("purple", "violet", "royal", "elegant")}

W, H = Inches(13.333), Inches(7.5)


def theme_names() -> List[str]:
    return list(THEMES)


def pick_themes(message: str, count: int, offset: int = 0) -> List[str]:
    """Themes the user named by colour/mood first, then the rest in rotation (offset varies
    the choice between requests so a 'make it different' gets a new look)."""
    text = (message or "").lower()
    named = [t for t, words in KEYWORDS.items() if any(w in text for w in words)]
    names = theme_names()
    rest = [names[(offset + i) % len(names)] for i in range(len(names))]
    ordered = named + [t for t in rest if t not in named]
    return ordered[:max(1, min(count, len(names)))]


def _rgb(hex_: str) -> RGBColor:
    return RGBColor.from_string(hex_)


def _rect(slide, left, top, width, height, color, shape=MSO_SHAPE.RECTANGLE):
    s = slide.shapes.add_shape(shape, left, top, width, height)
    s.fill.solid()
    s.fill.fore_color.rgb = _rgb(color)
    s.line.fill.background()
    s.shadow.inherit = False
    s.name = "Theme decoration"
    tree = slide.shapes._spTree  # decorations go behind the text (index 0/1 are the group properties)
    tree.remove(s._element)
    tree.insert(2, s._element)
    return s


def _bg(slide, color):
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = _rgb(color)


def _style(shape, left, top, width, height, size, color, font, bold=False, align=PP_ALIGN.LEFT,
           anchor=MSO_ANCHOR.TOP, level1=None):
    shape.left, shape.top, shape.width, shape.height = left, top, width, height
    tf = shape.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    for i, p in enumerate(tf.paragraphs):
        p.alignment = align
        sz, col = (size, color) if not (level1 and p.level) else level1
        for r in p.runs:
            r.font.size = Pt(sz)
            r.font.bold = bold
            r.font.name = font
            r.font.color.rgb = _rgb(col)


def _footer(slide, t):
    _rect(slide, 0, H - Inches(0.12), W, Inches(0.12), t["accent"])


def build_theme(name: str) -> bytes:
    t = THEMES[name]
    prs = Presentation()
    prs.slide_width, prs.slide_height = W, H
    title_l, content_l, section_l, only_l = (prs.slide_layouts[i] for i in (0, 1, 2, 5))
    margin = Inches(0.8)

    # title slide: dark background, big accent circle, accent rule under the title
    s = prs.slides.add_slide(title_l)
    _bg(s, t["dark"])
    _rect(s, W - Inches(4.6), Inches(-1.6), Inches(6.2), Inches(6.2), t["accent2"], MSO_SHAPE.OVAL)
    _rect(s, W - Inches(2.4), H - Inches(2.6), Inches(3.6), Inches(3.6), t["accent"], MSO_SHAPE.OVAL)
    _rect(s, margin, Inches(4.25), Inches(1.6), Inches(0.09), t["accent"])
    s.shapes.title.text = "Presentation Title"
    _style(s.shapes.title, margin, Inches(1.6), Inches(7.9), Inches(2.5), 42, "FFFFFF", t["head"], bold=True, anchor=MSO_ANCHOR.BOTTOM)
    s.placeholders[1].text = "Subtitle"
    _style(s.placeholders[1], margin, Inches(4.5), Inches(7.9), Inches(1.4), 20, t["accent"], t["body"])

    # section slide: accent2 background, big number-like block
    s = prs.slides.add_slide(section_l)
    _bg(s, t["accent2"] if t["style"] == "band" else t["dark"])
    _rect(s, 0, 0, Inches(0.35), H, t["accent"])
    _rect(s, margin, Inches(3.75), Inches(1.2), Inches(0.08), t["accent"])
    s.shapes.title.text = "Section"
    _style(s.shapes.title, margin, Inches(2.0), Inches(10.5), Inches(1.7), 40, "FFFFFF", t["head"], bold=True, anchor=MSO_ANCHOR.BOTTOM)
    s.placeholders[1].text = "Section subtitle"
    _style(s.placeholders[1], margin, Inches(4.0), Inches(10.5), Inches(1.2), 20, "E5E7EB", t["body"])

    def content_frame(slide, title_text):
        _bg(slide, t["light"])
        if t["style"] == "band":
            _rect(slide, 0, 0, W, Inches(1.35), t["dark"])
            _rect(slide, 0, Inches(1.35), W, Inches(0.07), t["accent"])
            _style(slide.shapes.title, margin, Inches(0.2), Inches(9.3), Inches(1.0), 30, "FFFFFF", t["head"],
                   bold=True, anchor=MSO_ANCHOR.MIDDLE)
        else:
            _rect(slide, 0, 0, Inches(0.3), H, t["dark"])
            _rect(slide, margin, Inches(1.32), Inches(1.4), Inches(0.07), t["accent"])
            _style(slide.shapes.title, margin, Inches(0.3), Inches(9.3), Inches(1.0), 30, t["dark"], t["head"],
                   bold=True, anchor=MSO_ANCHOR.BOTTOM)
        slide.shapes.title.text_frame.paragraphs[0].runs[0].text = title_text
        _footer(slide, t)

    # content slide with a level-1 prototype paragraph
    s = prs.slides.add_slide(content_l)
    s.shapes.title.text = "Content"
    content_frame(s, "Content")
    body = s.placeholders[1].text_frame
    body.text = "Main point"
    sub = body.add_paragraph()
    sub.text = "Supporting detail"
    sub.level = 1
    _style(s.placeholders[1], margin, Inches(1.75), W - 2 * margin, Inches(5.2), 22, t["text"], t["body"],
           level1=(18, t["muted"]))

    # table slide
    s = prs.slides.add_slide(only_l)
    s.shapes.title.text = "Table"
    content_frame(s, "Table")
    rows = [("Item", "Value", "Note"), ("A", "1", "-"), ("B", "2", "-")]
    gf = s.shapes.add_table(len(rows), 3, margin, Inches(1.9), W - 2 * margin, Inches(0.5) * len(rows))
    for r_i, row in enumerate(rows):
        for c_i, v in enumerate(row):
            cell = gf.table.cell(r_i, c_i)
            cell.text = v
            cell.fill.solid()
            cell.fill.fore_color.rgb = _rgb(t["dark"]) if r_i == 0 else _rgb("FFFFFF" if r_i % 2 else "EEF2F7")
            for p in cell.text_frame.paragraphs:
                for r in p.runs:
                    r.font.size, r.font.name, r.font.bold = Pt(15), t["body"], r_i == 0
                    r.font.color.rgb = _rgb("FFFFFF" if r_i == 0 else t["text"])

    # closing slide (same art as the title, centred)
    s = prs.slides.add_slide(title_l)
    _bg(s, t["dark"])
    _rect(s, Inches(-1.5), Inches(-1.5), Inches(4.5), Inches(4.5), t["accent2"], MSO_SHAPE.OVAL)
    _rect(s, W - Inches(2.6), H - Inches(2.6), Inches(4), Inches(4), t["accent"], MSO_SHAPE.OVAL)
    s.shapes.title.text = "Thank You"
    _style(s.shapes.title, Inches(1.5), Inches(2.3), W - Inches(3), Inches(1.6), 48, "FFFFFF", t["head"], bold=True,
           align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.BOTTOM)
    s.placeholders[1].text = "Questions?"
    _style(s.placeholders[1], Inches(1.5), Inches(4.1), W - Inches(3), Inches(1.2), 22, t["accent"], t["body"], align=PP_ALIGN.CENTER)

    prs.core_properties.title = f"{t['label']} theme"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


@lru_cache(maxsize=None)
def themed_pptx_template(name: str) -> bytes:
    return build_theme(name)


# ── logos ────────────────────────────────────────────────────────────────

def extract_logos(source, ext: str, limit: int = 2) -> List[bytes]:
    """Brand images from the first pages of a source document (cover-page logos).
    Small-to-medium, roughly logo-shaped images only; photos and full-page scans are skipped."""
    from PIL import Image

    candidates: List[bytes] = []
    try:
        if ext == "pdf":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(source) if isinstance(source, bytes) else str(source))
            for page in reader.pages[:2]:
                for img in page.images:
                    try:
                        candidates.append(img.data)
                    except Exception:
                        continue
                if candidates:
                    break
        elif ext in ("docx", "pptx"):
            import zipfile

            prefix = "word/media/" if ext == "docx" else "ppt/media/"
            with zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else str(source)) as z:
                for n in sorted(z.namelist()):
                    if n.startswith(prefix) and n.lower().rsplit(".", 1)[-1] in ("png", "jpg", "jpeg", "gif", "bmp"):
                        candidates.append(z.read(n))
                    if len(candidates) >= 6:
                        break
    except Exception as exc:
        logger.info("Logo extraction failed (%s): %s", ext, exc)
        return []

    out: List[bytes] = []
    seen = set()
    for data in candidates:
        try:
            im = Image.open(io.BytesIO(data))
            im.load()
        except Exception:
            continue
        w, h = im.size
        if w < 48 or h < 48 or not (0.25 <= w / h <= 5) or w * h > 2500 * 2500:
            continue
        if im.mode in ("1", "L") and w * h > 1500 * 1500:
            continue  # scanned page, not a logo
        digest = hashlib.md5(im.tobytes()[:200000]).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA")
        im.thumbnail((800, 800))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        out.append(buf.getvalue())
        if len(out) >= limit:
            break
    return out


def add_logos(pptx_bytes: bytes, logos: List[bytes]) -> bytes:
    """Put the logos on a small white card: large on the first/last slide, small in the
    top-right corner of the others (cards keep any logo readable on dark backgrounds)."""
    if not logos:
        return pptx_bytes
    from PIL import Image

    prs = Presentation(io.BytesIO(pptx_bytes))
    sw, sh = prs.slide_width, prs.slide_height
    slides = list(prs.slides)
    ratios = []
    for data in logos:
        w, h = Image.open(io.BytesIO(data)).size
        ratios.append(w / h)
    for i, slide in enumerate(slides):
        title = next((sh.text_frame.text for sh in slide.shapes if sh.is_placeholder and sh.has_text_frame
                      and sh.placeholder_format.type in (1, 3)), "")  # TITLE / CENTER_TITLE
        big = i == 0 or (i == len(slides) - 1 and title.strip().lower().startswith(("thank", "question")))
        height = int(sh * (0.13 if big else 0.075))
        pad = int(height * 0.18)
        widths = [int(height * r) for r in ratios]
        total = sum(widths) + pad * (len(widths) + 1)
        right = sw - int(sw * 0.03)
        top = int(sh * (0.06 if big else 0.035))
        left = right - total
        card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top - pad, total, height + 2 * pad)
        card.fill.solid()
        card.fill.fore_color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        card.line.fill.background()
        card.shadow.inherit = False
        card.name = "Logo card"
        x = left + pad
        for data, w in zip(logos, widths):
            pic = slide.shapes.add_picture(io.BytesIO(data), Emu(x), Emu(top), Emu(w), Emu(height))
            pic.name = "Logo"
            x += w + pad
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()



# ── figures (screenshots, charts, photos) from the source document ───────

_CAPTION = re.compile(r"^\s*((?:fig(?:ure)?|image|screenshot|chart|diagram)\.?\s*[\d.]+\s*[:.\-–]?.*)$", re.I)


def extract_figures(source: bytes, ext: str, limit: int = 12) -> List[Dict]:
    """Content images of a PDF/DOCX with their page and caption ("Figure 3.2: …").
    Cover logos (images on the first two pages), tiny icons and repeats are skipped."""
    from PIL import Image

    found: List[Dict] = []
    seen = set()

    def add(data: bytes, page: Optional[int], caption: Optional[str]) -> None:
        digest = hashlib.md5(data).hexdigest()
        if digest in seen:
            return
        seen.add(digest)
        try:
            im = Image.open(io.BytesIO(data))
            im.load()
        except Exception:
            return
        w, h = im.size
        if w < 200 or h < 120 or not (0.3 <= w / h <= 4):
            return
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGB")
        im.thumbnail((1600, 1600))
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        found.append({"id": f"F{len(found) + 1}", "page": page, "width": im.size[0], "height": im.size[1],
                      "caption": (caption or (f"Figure on page {page}" if page else "Figure"))[:160], "png": buf.getvalue()})

    try:
        if ext == "pdf":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(source))
            for n, page in enumerate(reader.pages[:2]):  # cover pages hold logos, not figures
                for img in page.images:
                    seen.add(hashlib.md5(img.data).hexdigest())
            for n, page in enumerate(reader.pages[2:400], start=3):
                images = list(page.images)
                if not images:
                    continue
                lines = (page.extract_text() or "").splitlines()
                captions = [m.group(1).strip() for m in map(_CAPTION.match, lines) if m]
                captions = [c.rsplit(" ", 1)[0] if c.endswith("-") else c for c in captions]  # wrapped caption line
                for k, img in enumerate(images):
                    add(img.data, n, captions[k] if k < len(captions) else None)
                    if len(found) >= limit:
                        return found
        elif ext == "docx":
            import zipfile

            with zipfile.ZipFile(io.BytesIO(source)) as z:
                media = [n for n in sorted(z.namelist()) if n.startswith("word/media/")]
                for name in media[1:]:  # the first picture is usually the cover logo
                    add(z.read(name), None, None)
                    if len(found) >= limit:
                        break
    except Exception as exc:
        logger.info("Figure extraction failed (%s): %s", ext, exc)
    return found
