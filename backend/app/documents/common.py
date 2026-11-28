"""Shared helpers for reading Office Open XML documents."""
from __future__ import annotations

import zipfile
from io import BytesIO
from typing import Any, Optional

EMU_PER_CM = 360000
EMU_PER_INCH = 914400

SUPPORTED_TEMPLATE_TYPES = {"docx", "pptx", "xlsx"}
SUPPORTED_KNOWLEDGE_TYPES = {"pdf", "txt", "md"}
SUPPORTED_DATA_TYPES = {"csv", "tsv", "json", "jsonl", "parquet", "xlsx"}
ALL_SUPPORTED = SUPPORTED_TEMPLATE_TYPES | SUPPORTED_KNOWLEDGE_TYPES | SUPPORTED_DATA_TYPES

MIME_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
    "txt": "text/plain",
    "md": "text/markdown",
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "json": "application/json",
    "jsonl": "application/x-ndjson",
    "parquet": "application/vnd.apache.parquet",
}


class DocumentError(ValueError):
    """A user-facing problem with a document (bad file, unknown element id, ...)."""


def cm(emu: Optional[int]) -> Optional[float]:
    return None if emu is None else round(int(emu) / EMU_PER_CM, 2)


def color_hex(color_format: Any) -> Optional[str]:
    """Hex of a python-docx / python-pptx ColorFormat, or the theme color name."""
    if color_format is None:
        return None
    try:
        if color_format.type is None:
            return None
        rgb = getattr(color_format, "rgb", None)
        if rgb is not None:
            return f"#{rgb}"
    except (AttributeError, ValueError, TypeError):
        pass
    try:
        theme = color_format.theme_color
        if theme is not None:
            return f"theme:{str(theme).split('.')[-1].split(' ')[0].lower()}"
    except (AttributeError, ValueError, TypeError):
        pass
    return None


# Linked (not embedded) content is fetched by office engines when rendering, so a crafted document could
# make the server request internal URLs (SSRF) or read local files into the PDF. Hyperlinks are fine.
_RISKY_LINK_TYPES = ("/image", "/oleObject", "/attachedTemplate", "/frame", "/subDocument", "/package",
                     "/externalLinkPath", "/video", "/audio", "/media")


def _unsafe_external_link(rels_xml: bytes) -> bool:
    import re

    for tag in re.findall(rb"<Relationship\b[^>]*>", rels_xml):
        if b'TargetMode="External"' not in tag:
            continue
        target = (re.search(rb'Target="([^"]*)"', tag) or [b"", b""])[1].strip().lower()
        rel_type = (re.search(rb'Type="([^"]*)"', tag) or [b"", b""])[1].decode(errors="replace")
        if target.startswith((b"file:", b"\\\\", b"//")) or rel_type.endswith(_RISKY_LINK_TYPES):
            return True
    return False


def check_ooxml_package(data, max_ratio: int = 40, floor: int = 512 * 1024 * 1024, max_entries: int = 20000) -> None:
    """Reject zip bombs, macro-enabled packages and non-OOXML files before parsing.

    A package may expand to max(512 MB, 40x its compressed size): real spreadsheets
    compress 5-15x, zip bombs thousands of times."""
    try:
        with zipfile.ZipFile(BytesIO(data) if isinstance(data, (bytes, bytearray)) else str(data)) as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise DocumentError("The file has too many internal parts.")
            compressed = sum(i.compress_size for i in infos)
            if sum(i.file_size for i in infos) > max(floor, max_ratio * compressed):
                raise DocumentError("The file expands to an unsafe size (possible zip bomb).")
            names = {i.filename for i in infos}
            if "[Content_Types].xml" not in names:
                raise DocumentError("Not a valid Office document.")
            if any(n.lower().endswith("vbaproject.bin") for n in names):
                raise DocumentError("Macro-enabled documents are not accepted.")
            for name in names:
                if name.endswith(".rels") and _unsafe_external_link(zf.read(name)):
                    raise DocumentError("The document links to external or local files (linked images, objects or "
                                        "templates). Please embed them and upload again.")
    except zipfile.BadZipFile as exc:
        raise DocumentError("The file is corrupted or not an Office document.") from exc


def short(text: str, limit: int = 160) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
