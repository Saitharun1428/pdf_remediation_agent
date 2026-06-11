"""
Ghostscript-based font embedding pre-pass.

PDF/UA-1 (ISO 14289-1, 7.21.4.1) requires every font used for rendering
to be embedded. Re-distilling through Ghostscript's pdfwrite device
embeds substitutes for unembedded (typically Base-14) fonts while
preserving text, geometry, and annotations.

Ghostscript is optional infrastructure, like Tesseract and veraPDF:
when no binary is available callers skip the pre-pass and the PDF/UA
audit reports the unembedded fonts instead, so the document escalates
to human review rather than publishing non-compliant.

Set ``GHOSTSCRIPT_CMD`` in ``.env`` when the binary is not on PATH.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional, Union

import pikepdf

PathLike = Union[str, Path]

_FONT_FILE_KEYS = ("/FontFile", "/FontFile2", "/FontFile3")


def find_unembedded_fonts(pdf_path: PathLike) -> list[str]:
    """BaseFont names of fonts used for rendering that are not embedded."""
    names: set[str] = set()
    with pikepdf.open(str(pdf_path)) as pdf:
        for obj in pdf.objects:
            try:
                if not isinstance(obj, pikepdf.Dictionary):
                    continue
                if str(obj.get("/Type", "")) != "/Font":
                    continue
                subtype = str(obj.get("/Subtype", ""))
                if subtype == "/Type3":
                    continue  # glyph procedures are embedded by definition
                font = obj
                if subtype == "/Type0":
                    descendants = obj.get("/DescendantFonts", None)
                    if descendants is None or len(descendants) == 0:
                        continue
                    font = descendants[0]
                descriptor = font.get("/FontDescriptor", None)
                if descriptor is None or not any(
                    key in descriptor for key in _FONT_FILE_KEYS
                ):
                    names.add(str(font.get("/BaseFont", "?")).lstrip("/"))
            except Exception:
                continue
    return sorted(names)


def has_form_fields(pdf_path: PathLike) -> bool:
    """True when the document carries an AcroForm field tree.

    Ghostscript's pdfwrite does not reliably preserve /AcroForm, so the
    font-embedding re-distill must never run on fillable forms — losing
    the field tree is worse than an unembedded font, which the audit
    catches and escalates.
    """
    try:
        with pikepdf.open(str(pdf_path)) as pdf:
            acro = pdf.Root.get("/AcroForm", None)
            if acro is None:
                return False
            fields = acro.get("/Fields", None)
            return fields is not None and len(fields) > 0
    except Exception:
        return False


def ghostscript_cmd() -> Optional[str]:
    """Path to the Ghostscript binary, or None when unavailable."""
    cmd = os.getenv("GHOSTSCRIPT_CMD", "").strip()
    if cmd and Path(cmd).is_file():
        return cmd
    return shutil.which("gs")


def embed_fonts(
    source_pdf: PathLike, output_pdf: PathLike, *, timeout: int = 300
) -> bool:
    """Re-distill ``source_pdf`` so all fonts are embedded.

    Returns False (and writes nothing usable) when Ghostscript is
    unavailable or the conversion fails — callers fall back to the
    original file.
    """
    gs = ghostscript_cmd()
    if gs is None:
        return False
    source_pdf = Path(source_pdf)
    output_pdf = Path(output_pdf)
    cmd = [
        gs,
        "-dBATCH",
        "-dNOPAUSE",
        "-dQUIET",
        "-dSAFER",
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.7",
        "-dEmbedAllFonts=true",
        "-dSubsetFonts=true",
        "-dCompressFonts=true",
        "-dPreserveAnnots=true",
        "-o",
        str(output_pdf),
        # pdfwrite ships the Base-14 fonts in its default /NeverEmbed
        # list; EmbedAllFonts alone does not override it.
        "-c",
        "<</NeverEmbed []>> setdistillerparams",
        "-f",
        str(source_pdf),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except Exception:
        return False
    if (
        proc.returncode != 0
        or not output_pdf.exists()
        or output_pdf.stat().st_size == 0
    ):
        return False
    return True


__all__ = ["find_unembedded_fonts", "ghostscript_cmd", "embed_fonts"]
