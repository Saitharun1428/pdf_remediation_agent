"""
PyMuPDF helpers used by the Triage Agent (and later by OCR / Tagging).

Each function takes either a path or an already-open `fitz.Document`, and is
side-effect-free. The goal is a small, testable surface area so the agent
can compose features without re-opening PDFs.

Conventions
-----------
- "Sampled pages" = the first N pages (default 3). PDFs are usually
  homogeneous near the front, and bounding most calls keeps triage fast.
- All ratios are in [0.0, 1.0]. Confidences are also in [0.0, 1.0].
- We never raise on an empty PDF — we return neutral defaults so the
  triage agent can still produce a routing decision.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Union

import fitz  # PyMuPDF

# PyMuPDF >= 1.26 prints a "consider pymupdf_layout" advisory to *stdout*
# on first get_text() call, which corrupts machine-readable (--json) CLI
# output. Disable it via the official switch where available.
if hasattr(fitz, "no_recommend_layout"):
    fitz.no_recommend_layout()


PathLike = Union[str, Path]
DocOrPath = Union[fitz.Document, PathLike]

DEFAULT_SAMPLE_PAGES = 3


# ---------------------------------------------------------------------------
# Lifecycle helpers
# ---------------------------------------------------------------------------


@contextmanager
def open_pdf(source: DocOrPath) -> Iterator[fitz.Document]:
    """Yield a `fitz.Document`. Closes it only if we opened it ourselves."""
    if isinstance(source, fitz.Document):
        yield source
        return
    doc = fitz.open(str(source))
    try:
        yield doc
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# Feature container
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PdfFeatures:
    """Snapshot of everything triage needs from the PDF in one pass."""

    page_count: int
    sampled_pages: int
    has_text_layer: bool
    text_layer_ratio: float        # chars per (page area / 1000), averaged
    image_area_ratio: float        # avg fraction of page area covered by images
    image_count: int               # total images across sampled pages
    has_acroform: bool
    has_tables: bool
    is_multi_column: bool
    column_count: int
    scan_confidence: float         # 0..1; high = looks like a scan
    rotation_detected: bool


# ---------------------------------------------------------------------------
# Individual feature extractors
# ---------------------------------------------------------------------------


def get_page_count(source: DocOrPath) -> int:
    with open_pdf(source) as doc:
        return doc.page_count


def has_text_layer(source: DocOrPath, sample_pages: int = DEFAULT_SAMPLE_PAGES) -> bool:
    """True if any sampled page contains at least 20 characters of real text.

    The 20-char threshold filters out scanned PDFs that have a stray
    watermark or page-number text layer but are functionally image-only.
    """
    with open_pdf(source) as doc:
        for i in range(min(sample_pages, doc.page_count)):
            text = doc[i].get_text("text").strip()
            if len(text) >= 20:
                return True
    return False


def text_layer_ratio(source: DocOrPath, sample_pages: int = DEFAULT_SAMPLE_PAGES) -> float:
    """Average characters per 1000 sq-points of page area.

    Typical born-digital prose page: 1.5–4.0.
    Scanned page with no OCR layer: ~0.0.
    Use < 0.05 as the "definitely no real text" cutoff.
    """
    with open_pdf(source) as doc:
        if doc.page_count == 0:
            return 0.0
        ratios: list[float] = []
        for i in range(min(sample_pages, doc.page_count)):
            page = doc[i]
            area = max(page.rect.width * page.rect.height, 1.0)
            chars = len(page.get_text("text"))
            ratios.append(chars / (area / 1000.0))
        return sum(ratios) / len(ratios) if ratios else 0.0


def image_area_ratio(source: DocOrPath, sample_pages: int = DEFAULT_SAMPLE_PAGES) -> tuple[float, int]:
    """Return (avg fraction of page area covered by images, total image count).

    For a page-sized scan, the ratio is ~1.0. For a born-digital page with
    a small figure, it's typically < 0.3.
    """
    with open_pdf(source) as doc:
        if doc.page_count == 0:
            return 0.0, 0
        per_page_ratios: list[float] = []
        total_images = 0
        for i in range(min(sample_pages, doc.page_count)):
            page = doc[i]
            page_area = max(page.rect.width * page.rect.height, 1.0)
            covered = 0.0
            for img in page.get_images(full=True):
                xref = img[0]
                for rect in page.get_image_rects(xref):
                    covered += rect.width * rect.height
                total_images += 1
            per_page_ratios.append(min(covered / page_area, 1.0))
        avg = sum(per_page_ratios) / len(per_page_ratios) if per_page_ratios else 0.0
        return avg, total_images


def has_acroform(source: DocOrPath) -> bool:
    """True if the PDF declares interactive form fields (AcroForm)."""
    with open_pdf(source) as doc:
        try:
            if bool(doc.is_form_pdf):
                return True
        except Exception:
            pass
        try:
            fields = list(doc.load_page(0).widgets() or [])
            return len(fields) > 0
        except Exception:
            return False


def has_tables(source: DocOrPath, sample_pages: int = DEFAULT_SAMPLE_PAGES) -> bool:
    """True if PyMuPDF's table finder reports at least one table.

    `page.find_tables()` lives on PyMuPDF >= 1.23. We catch AttributeError
    so older installs degrade gracefully (return False).
    """
    with open_pdf(source) as doc:
        for i in range(min(sample_pages, doc.page_count)):
            page = doc[i]
            try:
                tables = page.find_tables()
                if tables and len(tables.tables) > 0:
                    return True
            except (AttributeError, RuntimeError):
                return False
    return False


def detect_columns(
    source: DocOrPath,
    sample_pages: int = DEFAULT_SAMPLE_PAGES,
    min_spans: int = 6,
) -> int:
    """Cheap column counter via x-coordinate histogramming of text spans.

    Uses span-level coordinates from `get_text('dict')` rather than coarse
    block-level coords, which catches two-column layouts more reliably.

    Algorithm:
      1. Collect the x0 of every text span on the sampled pages.
      2. Snap each x0 to 5% buckets of page width.
      3. The number of "popular" buckets (each holding >= 15% of spans)
         is the column count, clamped to [1, 4].

    Returns 1 if the page is empty or has too few spans to judge.
    """
    with open_pdf(source) as doc:
        if doc.page_count == 0:
            return 1
        votes: list[int] = []
        for i in range(min(sample_pages, doc.page_count)):
            page = doc[i]
            width = max(page.rect.width, 1.0)
            x_positions: list[float] = []
            page_dict = page.get_text("dict")
            for block in page_dict.get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        text = (span.get("text") or "").strip()
                        if text:
                            x_positions.append(span["bbox"][0])
            if len(x_positions) < min_spans:
                continue
            buckets: dict[int, int] = {}
            for x0 in x_positions:
                bucket = int((x0 / width) * 20)  # 5% buckets
                buckets[bucket] = buckets.get(bucket, 0) + 1
            threshold = max(1, int(len(x_positions) * 0.15))
            popular = sum(1 for c in buckets.values() if c >= threshold)
            votes.append(max(1, min(popular, 4)))
        if not votes:
            return 1
        counts: dict[int, int] = {}
        for v in votes:
            counts[v] = counts.get(v, 0) + 1
        best = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
        return best[0]


def detect_rotation(source: DocOrPath, sample_pages: int = DEFAULT_SAMPLE_PAGES) -> bool:
    """True if any sampled page declares a non-zero rotation."""
    with open_pdf(source) as doc:
        for i in range(min(sample_pages, doc.page_count)):
            if doc[i].rotation % 360 != 0:
                return True
    return False


def scan_confidence(
    text_ratio: float,
    img_ratio: float,
    text_layer: bool,
) -> float:
    """Combine signals into a single 0..1 'this is a scanned image' score.

    Heuristic weights:
      - no text layer at all: +0.6
      - very low text density (<0.05 chars/1k sq-pt): up to +0.25
      - high image coverage (>0.6 of page area): up to +0.15
    Clamped to [0.0, 1.0].
    """
    score = 0.0
    if not text_layer:
        score += 0.6
    if text_ratio < 0.05:
        score += 0.25 * (1.0 - min(text_ratio / 0.05, 1.0))
    if img_ratio > 0.6:
        score += 0.15 * min((img_ratio - 0.6) / 0.4, 1.0)
    return max(0.0, min(score, 1.0))


# ---------------------------------------------------------------------------
# One-shot orchestrator
# ---------------------------------------------------------------------------


def extract_features(
    source: DocOrPath,
    sample_pages: int = DEFAULT_SAMPLE_PAGES,
) -> PdfFeatures:
    """Open the PDF once and compute every triage signal at the same time.

    Cheaper than calling each helper separately because we hold the doc
    open and visit each page exactly once where possible.
    """
    with open_pdf(source) as doc:
        page_count = doc.page_count
        sampled = min(sample_pages, page_count)
        text_layer = has_text_layer(doc, sampled)
        t_ratio = text_layer_ratio(doc, sampled)
        i_ratio, i_count = image_area_ratio(doc, sampled)
        acroform = has_acroform(doc)
        tables = has_tables(doc, sampled)
        columns = detect_columns(doc, sampled)
        rotated = detect_rotation(doc, sampled)
        confidence = scan_confidence(t_ratio, i_ratio, text_layer)

    return PdfFeatures(
        page_count=page_count,
        sampled_pages=sampled,
        has_text_layer=text_layer,
        text_layer_ratio=t_ratio,
        image_area_ratio=i_ratio,
        image_count=i_count,
        has_acroform=acroform,
        has_tables=tables,
        is_multi_column=columns >= 2,
        column_count=columns,
        scan_confidence=confidence,
        rotation_detected=rotated,
    )
