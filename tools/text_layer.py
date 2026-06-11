"""
Invisible OCR text layer writer.

A scanned PDF contains only page images: there are no text-show
operators, so MCID marked-content tagging has nothing to wrap and
assistive technology has nothing to read, regardless of structure
elements. Writing the recognised text invisibly (render mode 3) at the
position OCR reported makes the document selectable, searchable, and
taggable — the same technique every commercial OCR tool uses.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

import fitz  # PyMuPDF

from models.schemas import OCRResult

PathLike = Union[str, Path]


def add_text_layer(
    source_pdf: PathLike, output_pdf: PathLike, ocr: OCRResult
) -> int:
    """Write OCR blocks as invisible text; returns blocks written."""
    source_pdf = Path(source_pdf)
    output_pdf = Path(output_pdf)
    written = 0

    with fitz.open(str(source_pdf)) as doc:
        for block in ocr.blocks:
            text = block.text.strip()
            if not text:
                continue
            page_index = block.bbox.page
            if page_index < 0 or page_index >= doc.page_count:
                continue
            page = doc[page_index]
            height = max(block.bbox.y1 - block.bbox.y0, 1.0)
            font_size = block.font_size or height * 0.85
            # Baseline sits just above the bbox bottom edge.
            origin = (block.bbox.x0, block.bbox.y1 - 0.2 * font_size)
            try:
                page.insert_text(
                    origin,
                    text,
                    fontsize=font_size,
                    fontname="helv",
                    render_mode=3,  # invisible: fill no glyphs
                )
                written += 1
            except Exception:
                continue
        doc.save(str(output_pdf))
    return written


__all__ = ["add_text_layer"]
