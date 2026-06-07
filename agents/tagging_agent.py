"""
Agent 3 — Structure Tagging.

STATUS: Stub (Week 5 deliverable — last because it's the trickiest).

Will accept either an OCRResult (from Agent 2) or a born-digital PDF
directly, and produce a fully tagged PDF (PDF/UA-compatible) with:

  - <H1>..<H6> heading hierarchy
  - <P> for body text
  - <L>/<LI>/<Lbl>/<LBody> for lists
  - <Table>/<TR>/<TH>/<TD> for tables with header rows correctly marked
  - <Figure> for images (alt text supplied by Agent 4)
  - <Artifact> for headers, footers, page numbers

Hard problems it solves: two-column journal articles, footnotes, sidebars,
multi-language runs.

Self-correction: simulates screen-reader reading order and flags out-of-order
content (e.g. "Chapter 3" appearing before "Chapter 1").
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

from models.schemas import AltTextResult, OCRResult, TaggedDocument


PathLike = Union[str, Path]


def tag_document(
    pdf_path: PathLike,
    *,
    ocr_result: Optional[OCRResult] = None,
    alt_text: Optional[AltTextResult] = None,
    output_path: Optional[PathLike] = None,
) -> TaggedDocument:
    """Write a tagged PDF and return its structure tree."""
    raise NotImplementedError("Tagging agent is the Week 5 deliverable.")


__all__ = ["tag_document"]
