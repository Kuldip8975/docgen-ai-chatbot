"""Convert DOCX/PPTX/XLSX to PDF with a real office engine, so the PDF looks exactly
like the document (fonts, masters, logos, page setup).

Engines, in order:
  1. LibreOffice headless (`soffice --convert-to pdf`) — Linux/Docker/production.
  2. Microsoft Office via COM (Windows development machines with Office installed).
Conversions run in a private temp folder with a timeout, one at a time per process
(office engines are not safe to drive concurrently).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from app.documents.common import DocumentError

_lock = threading.Lock()
TIMEOUT = 180
WINDOWS_SOFFICE = (r"C:\Program Files\LibreOffice\program\soffice.exe", r"C:\Program Files (x86)\LibreOffice\program\soffice.exe")


def _soffice() -> str | None:
    custom = os.environ.get("LIBREOFFICE_PATH")
    for candidate in (custom, shutil.which("soffice"), shutil.which("libreoffice"), *WINDOWS_SOFFICE):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _libreoffice(src: Path, out_dir: Path, binary: str) -> Path:
    profile = out_dir / "lo-profile"  # isolated profile: no clashes with a running LibreOffice
    cmd = [binary, f"-env:UserInstallation=file:///{profile.as_posix().lstrip('/')}", "--headless", "--norestore",
           "--convert-to", "pdf", "--outdir", str(out_dir), str(src)]
    subprocess.run(cmd, check=True, timeout=TIMEOUT, capture_output=True)
    return out_dir / f"{src.stem}.pdf"


_COM_SCRIPT = {
    "pptx": "$a = New-Object -ComObject PowerPoint.Application; try { $p = $a.Presentations.Open($src, $true, $false, $false); $p.SaveAs($dst, 32); $p.Close() } finally { $a.Quit() }",
    "docx": "$a = New-Object -ComObject Word.Application; $a.Visible = $false; try { $d = $a.Documents.Open($src, $false, $true); $d.ExportAsFixedFormat($dst, 17); $d.Close($false) } finally { $a.Quit() }",
    "xlsx": "$a = New-Object -ComObject Excel.Application; $a.Visible = $false; $a.DisplayAlerts = $false; try { $w = $a.Workbooks.Open($src, 0, $true); $w.ExportAsFixedFormat(0, $dst); $w.Close($false) } finally { $a.Quit() }",
}


def _office_com(src: Path, out_dir: Path, ext: str) -> Path:
    dst = out_dir / f"{src.stem}.pdf"
    def quote(path: Path) -> str:  # PowerShell single-quoted literal: double any quote in the (temp) path
        return "'" + str(path).replace("'", "''") + "'"

    script = f"$ErrorActionPreference = 'Stop'; $src = {quote(src)}; $dst = {quote(dst)}; " + _COM_SCRIPT[ext]
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                   check=True, timeout=TIMEOUT, capture_output=True)
    return dst


def available_engine() -> str | None:
    if _soffice():
        return "libreoffice"
    if os.name == "nt" and shutil.which("powershell"):
        return "microsoft-office"
    return None


def to_pdf(data: bytes, ext: str) -> bytes:
    if ext not in _COM_SCRIPT:
        raise DocumentError(f"PDF export supports DOCX, PPTX and XLSX, not .{ext}.")
    engine = available_engine()
    if engine is None:
        raise DocumentError("PDF export needs LibreOffice on the server (it is included in the Docker image).")
    with _lock, tempfile.TemporaryDirectory(prefix="docgen-pdf-") as tmp:
        tmp_dir = Path(tmp)
        src = tmp_dir / f"document.{ext}"  # fixed safe name: never pass user filenames to a shell
        src.write_bytes(data)
        try:
            if engine == "libreoffice":
                out = _libreoffice(src, tmp_dir, _soffice())
            else:
                out = _office_com(src, tmp_dir, ext)
        except subprocess.TimeoutExpired as exc:
            raise DocumentError("PDF conversion took too long.") from exc
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or b"").decode(errors="replace").strip().splitlines()[-1:] or [""]
            raise DocumentError(f"PDF conversion failed ({engine}): {detail[0][:200]}") from exc
        if not out.exists() or out.stat().st_size == 0:
            raise DocumentError(f"PDF conversion produced no file ({engine}).")
        return out.read_bytes()
