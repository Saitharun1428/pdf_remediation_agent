"""
AWS Textract client wrapper.

Production OCR engine for scanned academic content. Requires boto3 and AWS
credentials configured in .env.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Union

import fitz  # PyMuPDF

from models.schemas import BoundingBox, OCRBlock, OCRResult


PathLike = Union[str, Path]


def _has_credentials() -> bool:
    return bool(
        os.getenv("AWS_ACCESS_KEY_ID", "").strip()
        and os.getenv("AWS_SECRET_ACCESS_KEY", "").strip()
    )


def _blocks_from_textract(response: dict, page_index: int, page_height: float) -> list[OCRBlock]:
    blocks: list[OCRBlock] = []
    block_map = {b["Id"]: b for b in response.get("Blocks", [])}

    for block in response.get("Blocks", []):
        if block.get("BlockType") != "LINE":
            continue
        text = block.get("Text", "").strip()
        if not text:
            continue
        bbox_data = block.get("Geometry", {}).get("BoundingBox", {})
        left = bbox_data.get("Left", 0) * page_height * (612 / 792)  # approximate page width
        top = bbox_data.get("Top", 0) * page_height
        width = bbox_data.get("Width", 0) * page_height * (612 / 792)
        height = bbox_data.get("Height", 0) * page_height
        conf = block.get("Confidence", 0) / 100.0

        blocks.append(
            OCRBlock(
                text=text,
                bbox=BoundingBox(
                    x0=left,
                    y0=top,
                    x1=left + width,
                    y1=top + height,
                    page=page_index,
                ),
                confidence=round(conf, 3),
                font_size=round(max(8.0, height * 0.75), 1),
            )
        )
    return blocks


def extract(
    pdf_path: PathLike,
    *,
    region: str | None = None,
    confidence_threshold: float = 0.85,
) -> OCRResult:
    """Extract text via AWS Textract."""
    if not _has_credentials():
        raise RuntimeError(
            "AWS Textract requires AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY "
            "in .env. For local development, use engine='tesseract' instead."
        )

    try:
        import boto3
    except ImportError as exc:
        raise RuntimeError(
            "boto3 is required for Textract. Install with: pip install boto3"
        ) from exc

    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    region = region or os.getenv("AWS_REGION", "us-east-1")
    client = boto3.client(
        "textract",
        region_name=region,
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
    )

    all_blocks: list[OCRBlock] = []
    page_confidences: list[float] = []
    low_conf_pages = 0

    with fitz.open(str(pdf_path)) as doc:
        page_count = doc.page_count
        for page_index in range(page_count):
            page = doc[page_index]
            pix = page.get_pixmap(dpi=200)
            img_bytes = pix.tobytes("png")

            response = client.detect_document_text(Document={"Bytes": img_bytes})
            page_height = page.rect.height
            blocks = _blocks_from_textract(response, page_index, page_height)
            all_blocks.extend(blocks)

            if blocks:
                page_conf = sum(b.confidence for b in blocks) / len(blocks)
            else:
                page_conf = 0.0
            page_confidences.append(page_conf)
            if page_conf < confidence_threshold:
                low_conf_pages += 1

    avg_confidence = (
        sum(page_confidences) / len(page_confidences) if page_confidences else 0.0
    )
    low_ratio = low_conf_pages / page_count if page_count else 0.0
    escalated = low_ratio > 0.10

    escalation_reason: str | None = None
    if escalated:
        escalation_reason = (
            f"Textract confidence below {confidence_threshold:.0%} on "
            f"{low_conf_pages}/{page_count} pages ({low_ratio:.0%}). "
            "Document flagged for human review."
        )

    return OCRResult(
        source_pdf=str(pdf_path),
        blocks=all_blocks,
        page_count=page_count,
        avg_confidence=round(avg_confidence, 3),
        low_confidence_page_ratio=round(low_ratio, 3),
        engine="textract",
        escalated=escalated,
        escalation_reason=escalation_reason,
    )


__all__ = ["extract"]
