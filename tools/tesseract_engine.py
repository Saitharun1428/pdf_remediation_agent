"""
Tesseract OCR engine — renders PDF pages to images and extracts spatial text.

Each page is rasterised with PyMuPDF, optionally auto-rotated, then passed to
Tesseract. Word-level output is merged into line-level ``OCRBlock`` objects
with bounding boxes normalised back to PDF point coordinates (72 pt = 1 inch).

Set ``TESSERACT_CMD`` in ``.env`` on Windows when the binary is not on PATH.
"""

from __future__ import annotations

import os
import shutil
from typing import Optional

import fitz  # PyMuPDF
import pytesseract
from PIL import Image

from models.schemas import BoundingBox, OCRBlock


DEFAULT_DPI = 200


def configure_tesseract() -> None:
    """Point pytesseract at the binary from ``TESSERACT_CMD`` if set."""
    cmd = os.getenv("TESSERACT_CMD", "").strip()
    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd


def is_available() -> bool:
    """True if the Tesseract binary can be invoked."""
    configure_tesseract()
    if os.getenv("TESSERACT_CMD", "").strip():
        return os.path.isfile(os.getenv("TESSERACT_CMD", "").strip())
    if shutil.which("tesseract"):
        return True
    try:
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def render_page(page: fitz.Page, dpi: int = DEFAULT_DPI) -> tuple[Image.Image, float]:
    """Rasterise a PDF page to a PIL image.

    Returns ``(image, scale)`` where ``scale = dpi / 72`` converts pixel
    coords back to PDF points via ``pt = px / scale``.
    """
    scale = dpi / 72.0
    matrix = fitz.Matrix(scale, scale)
    pix = page.get_pixmap(matrix=matrix, alpha=False)
    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    rotation = page.rotation % 360
    if rotation == 90:
        image = image.rotate(-90, expand=True)
    elif rotation == 180:
        image = image.rotate(180, expand=True)
    elif rotation == 270:
        image = image.rotate(-270, expand=True)

    return image, scale


def _group_lines(
    data: dict,
    page_index: int,
    scale: float,
    rotation: int,
) -> list[OCRBlock]:
    """Merge Tesseract word records into line-level OCRBlock objects."""
    lines: dict[tuple[int, int, int], list[tuple[str, float, float, float, float, float]]] = {}

    n = len(data["text"])
    for i in range(n):
        text = (data["text"][i] or "").strip()
        if not text:
            continue
        try:
            conf_raw = float(data["conf"][i])
        except (ValueError, TypeError):
            continue
        if conf_raw < 0:
            continue

        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        left = float(data["left"][i])
        top = float(data["top"][i])
        width = float(data["width"][i])
        height = float(data["height"][i])
        lines.setdefault(key, []).append((text, conf_raw, left, top, width, height))

    blocks: list[OCRBlock] = []
    for words in lines.values():
        line_text = " ".join(w[0] for w in words)
        avg_conf = sum(w[1] for w in words) / len(words) / 100.0

        x0_px = min(w[2] for w in words)
        y0_px = min(w[3] for w in words)
        x1_px = max(w[2] + w[4] for w in words)
        y1_px = max(w[3] + w[5] for w in words)

        height_pt = (y1_px - y0_px) / scale
        font_size = max(8.0, height_pt * 0.75)

        blocks.append(
            OCRBlock(
                text=line_text,
                bbox=BoundingBox(
                    x0=x0_px / scale,
                    y0=y0_px / scale,
                    x1=x1_px / scale,
                    y1=y1_px / scale,
                    page=page_index,
                ),
                confidence=round(min(1.0, max(0.0, avg_conf)), 3),
                font_size=round(font_size, 1),
                rotation=rotation,
            )
        )

    blocks.sort(key=lambda b: (b.bbox.y0, b.bbox.x0))
    return blocks


def ocr_page(
    page: fitz.Page,
    page_index: int,
    *,
    dpi: int = DEFAULT_DPI,
    lang: str = "eng",
) -> tuple[list[OCRBlock], float]:
    """OCR one PDF page. Returns ``(blocks, page_avg_confidence)``."""
    configure_tesseract()
    image, scale = render_page(page, dpi=dpi)
    rotation = page.rotation % 360

    data = pytesseract.image_to_data(
        image,
        lang=lang,
        output_type=pytesseract.Output.DICT,
        config="--psm 3",
    )
    blocks = _group_lines(data, page_index, scale, rotation)
    if not blocks:
        return [], 0.0
    page_conf = sum(b.confidence for b in blocks) / len(blocks)
    return blocks, page_conf


def page_confidence_below(blocks: list[OCRBlock], threshold: float) -> bool:
    """True if the page's average line confidence is below ``threshold``."""
    if not blocks:
        return True
    avg = sum(b.confidence for b in blocks) / len(blocks)
    return avg < threshold
