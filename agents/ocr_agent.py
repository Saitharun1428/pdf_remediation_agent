"""
Agent 2 — OCR + Text Extraction.

Extracts text from scanned PDFs while preserving spatial layout (line-level
blocks with bounding boxes, estimated font size, and per-line confidence).

Engines:
  - ``tesseract`` (default) — local, free
  - ``textract`` — AWS Textract (requires credentials; Week 2 stub)

Self-correction: if confidence < threshold on > 10% of pages, set
``escalated=True`` and stop — do not pass a bad OCR result downstream.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Union

import fitz

from models.schemas import OCRBlock, OCRResult
from tools import tesseract_engine


PathLike = Union[str, Path]

LOW_CONFIDENCE_PAGE_RATIO_LIMIT = 0.10


def run_ocr(
    pdf_path: PathLike,
    *,
    engine: Literal["tesseract", "textract"] = "tesseract",
    confidence_threshold: float = 0.85,
    dpi: int = tesseract_engine.DEFAULT_DPI,
    lang: str = "eng",
) -> OCRResult:
    """Extract spatially-aware text from a scanned PDF."""
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    if engine == "textract":
        from tools.textract_client import extract as textract_extract
        return textract_extract(pdf_path, confidence_threshold=confidence_threshold)

    if not tesseract_engine.is_available():
        raise RuntimeError(
            "Tesseract is not installed or not on PATH. "
            "Install from https://github.com/UB-Mannheim/tesseract/wiki "
            "or set TESSERACT_CMD in .env to the full path to tesseract.exe"
        )

    all_blocks: list[OCRBlock] = []
    page_confidences: list[float] = []
    low_conf_pages = 0

    with fitz.open(str(pdf_path)) as doc:
        page_count = doc.page_count
        for page_index in range(page_count):
            blocks, page_conf = tesseract_engine.ocr_page(
                doc[page_index],
                page_index,
                dpi=dpi,
                lang=lang,
            )
            all_blocks.extend(blocks)
            page_confidences.append(page_conf)
            if tesseract_engine.page_confidence_below(blocks, confidence_threshold):
                low_conf_pages += 1

    avg_confidence = (
        sum(page_confidences) / len(page_confidences) if page_confidences else 0.0
    )
    low_ratio = low_conf_pages / page_count if page_count else 0.0

    escalated = low_ratio > LOW_CONFIDENCE_PAGE_RATIO_LIMIT
    escalation_reason: str | None = None
    if escalated:
        escalation_reason = (
            f"OCR confidence below {confidence_threshold:.0%} on "
            f"{low_conf_pages}/{page_count} pages ({low_ratio:.0%}). "
            "Document flagged for human review."
        )

    return OCRResult(
        source_pdf=str(pdf_path),
        blocks=all_blocks,
        page_count=page_count,
        avg_confidence=round(avg_confidence, 3),
        low_confidence_page_ratio=round(low_ratio, 3),
        engine="tesseract",
        escalated=escalated,
        escalation_reason=escalation_reason,
    )


__all__ = ["run_ocr", "LOW_CONFIDENCE_PAGE_RATIO_LIMIT"]
