"""Layout fidelity checks: compare the analysis of the original template with the
analysis of the generated/edited file and report what was preserved.

mode="edit": the output should be the same document with changed content, so
structure-level things (page setup, headers/footers, images, styles, masters,
merged cells, widths) must match.
mode="generate": new content in the template's design, so design-level things
(page setup, header/footer logos, theme, fonts, masters/layouts, header style,
column widths) must match, while content counts may differ.
"""
from __future__ import annotations

from typing import Any, Dict, List


def _check(checks: List[Dict[str, Any]], name: str, passed: bool, detail: str = "") -> None:
    checks.append({"name": name, "passed": bool(passed), "detail": detail})


def _subset_fonts(before: Dict[str, Any], after: Dict[str, Any], theme_fonts: List[str]) -> tuple:
    allowed = set(before.get("fonts_used", {})) | {f for f in theme_fonts if f}
    new = set(after.get("fonts_used", {})) - allowed
    return (not new, f"new fonts: {', '.join(sorted(new))}" if new else "only template fonts used")


def validate_layout(before: Dict[str, Any], after: Dict[str, Any], mode: str = "edit") -> Dict[str, Any]:
    ft = before.get("file_type")
    checks: List[Dict[str, Any]] = []
    warnings: List[str] = []

    if ft == "docx":
        b_ps, a_ps = before["page_setup"], after["page_setup"]
        same_page = [(x["page_width_cm"], x["page_height_cm"], x["orientation"]) for x in b_ps] == \
                    [(x["page_width_cm"], x["page_height_cm"], x["orientation"]) for x in a_ps]
        _check(checks, "Page size & orientation", same_page, f"{a_ps[0]['page_width_cm']}×{a_ps[0]['page_height_cm']} cm {a_ps[0]['orientation']}" if a_ps else "")
        _check(checks, "Margins", [x["margins_cm"] for x in b_ps] == [x["margins_cm"] for x in a_ps],
               ", ".join(f"{k} {v}" for k, v in a_ps[0]["margins_cm"].items() if k in ("top", "bottom", "left", "right")) if a_ps else "")
        hf_key = lambda hfs: [(h["kind"], len(h["images"]), h["has_table"]) for h in hfs]
        _check(checks, "Headers & footers (incl. logos)", hf_key(before["headers_footers"]) == hf_key(after["headers_footers"]),
               f"{sum(len(h['images']) for h in after['headers_footers'])} image(s) in headers/footers")
        if mode == "edit":
            hf_text_same = [h["text"] for h in before["headers_footers"]] == [h["text"] for h in after["headers_footers"]]
            if not hf_text_same:
                warnings.append("Header/footer text changed (expected only if you asked for it).")
            _check(checks, "Body images kept", len([i for i in after["images"]]) >= len(before["images"]),
                   f"{len(after['images'])} image(s)")
        _check(checks, "Theme colors & fonts", before.get("theme") == after.get("theme"),
               f"{after.get('theme', {}).get('heading_font')} / {after.get('theme', {}).get('body_font')}")
        theme = before.get("theme", {})
        ok, detail = _subset_fonts(before, after, [theme.get("heading_font"), theme.get("body_font")])
        _check(checks, "Fonts", ok, detail)
        b_styles, a_styles = before.get("styles", {}), after.get("styles", {})
        changed = [n for n in a_styles if n in b_styles and a_styles[n] != b_styles[n]]
        _check(checks, "Style definitions unchanged", not changed, f"changed: {', '.join(changed)}" if changed else f"{len(a_styles)} styles in use")
        if mode == "generate" and before["summary"]["tables"] and after["summary"]["tables"]:
            bt = next(b for b in before["blocks"] if b["type"] == "table")
            at = next(b for b in after["blocks"] if b["type"] == "table")
            _check(checks, "Table design (style, borders, header shading)",
                   (bt["style"], bt["borders"], bt["header_shading"]) == (at["style"], at["borders"], at["header_shading"]),
                   f"style {at['style']}, header fill {at['header_shading']}")

    elif ft == "pptx":
        _check(checks, "Slide size", before["slide_size_cm"] == after["slide_size_cm"],
               f"{after['slide_size_cm']['width']}×{after['slide_size_cm']['height']} cm")
        _check(checks, "Theme colors & fonts", before.get("theme") == after.get("theme"),
               f"{after.get('theme', {}).get('heading_font')} / {after.get('theme', {}).get('body_font')}")
        layout_names = lambda a: [[l["name"] for l in m["layouts"]] for m in a["masters"]]
        _check(checks, "Slide masters & layouts", layout_names(before) == layout_names(after),
               f"{after['summary']['masters']} master(s), {after['summary']['layouts']} layouts")
        deco = lambda a: [[(d["kind"], d["left_cm"], d["top_cm"], d["width_cm"], d["height_cm"]) for d in m["decorations"]] for m in a["masters"]]
        _check(checks, "Master graphics (logos, bars) & positions", deco(before) == deco(after),
               f"{sum(len(m['decorations']) for m in after['masters'])} master graphic(s)")
        allowed_layouts = {n for m in layout_names(before) for n in m}
        used = {s["layout"] for s in after["slides"]}
        _check(checks, "Slides use template layouts", used <= allowed_layouts, ", ".join(sorted(used)))
        theme = before.get("theme", {})
        ok, detail = _subset_fonts(before, after, [theme.get("heading_font"), theme.get("body_font")])
        _check(checks, "Fonts", ok, detail)
        if mode == "edit":
            slide_pics = lambda a: sorted((p["name"], p["left_cm"], p["top_cm"]) for p in a["pictures"] if p["slide"] != "master")
            if set(slide_pics(before)) - set(slide_pics(after)):
                warnings.append("Some slide pictures were removed (expected if slides were deleted).")
        # overflow heuristic: a lot of text in a small box
        for s in after["slides"]:
            for sh in s["shapes"]:
                if "paragraphs" in sh and sh.get("width_cm") and sh.get("height_cm"):
                    chars = sum(len(p["text"]) for p in sh["paragraphs"])
                    size = (sh.get("font") or {}).get("size_pt") or 18
                    capacity = (sh["width_cm"] * sh["height_cm"]) * 2200 / (size * size)
                    if chars > capacity * 1.15 and chars > 80:
                        warnings.append(f"Slide {s['number']}: text in '{sh['name']}' may overflow its box ({chars} chars).")

    elif ft == "xlsx":
        b_sheets = {s["name"]: s for s in before["sheets"]}
        a_sheets = after["sheets"]
        base = before["sheets"][0] if before["sheets"] else None
        for a in a_sheets:
            b = b_sheets.get(a["name"]) or base
            if b is None:
                continue
            widths_kept = all(a["column_widths"].get(k) == v for k, v in b["column_widths"].items())
            _check(checks, f"'{a['name']}': column widths", widths_kept, f"{len(a['column_widths'])} custom widths")
            if b.get("header_style") and a.get("header_style"):
                _check(checks, f"'{a['name']}': header style", b["header_style"] == a["header_style"],
                       f"fill {a['header_style'].get('fill')}, font {a['header_style']['font'].get('name')}")
            if b.get("data_style") and a.get("data_style"):
                _check(checks, f"'{a['name']}': data cell style (borders, number format)",
                       {k: b["data_style"][k] for k in ("border", "font", "fill")} == {k: a["data_style"][k] for k in ("border", "font", "fill")},
                       f"number format {a['data_style'].get('number_format')}")
            _check(checks, f"'{a['name']}': freeze panes", a["freeze_panes"] == b["freeze_panes"], str(a["freeze_panes"]))
            _check(checks, f"'{a['name']}': print setup", a["print"] == b["print"], f"{a['print']['orientation']}")
            if mode == "edit":
                _check(checks, f"'{a['name']}': merged cells kept", set(b["merged_cells"]) <= set(a["merged_cells"]), f"{len(a['merged_cells'])} merged ranges")
                _check(checks, f"'{a['name']}': images & charts kept", len(a["images"]) >= len(b["images"]) and a["charts"] >= b["charts"],
                       f"{len(a['images'])} image(s), {a['charts']} chart(s)")
            if mode == "edit" and b["conditional_formatting"] and not a["conditional_formatting"]:
                warnings.append(f"'{a['name']}': conditional formatting was lost.")

    passed = all(c["passed"] for c in checks)
    return {
        "passed": passed,
        "score": round(100 * sum(c["passed"] for c in checks) / len(checks)) if checks else 100,
        "checks": checks,
        "warnings": warnings,
    }
