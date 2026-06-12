"""
Agent 3 — Structure Tagging.

Accepts either an OCRResult (from Agent 2) or a born-digital PDF directly,
and produces a fully tagged PDF (PDF/UA-compatible) with logical structure.
"""

from __future__ import annotations

import tempfile
from collections import Counter
from pathlib import Path
from typing import Optional, Union

import fitz  # PyMuPDF

from models.schemas import (
    AltTextResult,
    BoundingBox,
    OCRBlock,
    OCRResult,
    StructureTag,
    TaggedDocument,
)
from tools.font_embedder import (
    embed_fonts,
    embed_fonts_direct,
    find_unembedded_fonts,
    has_form_fields,
)
from tools.glyph_recovery import recover_missing_unicode, transfer_tounicode
from tools.unicode_mapper import ensure_simple_tounicode
from tools.tag_writer import write_tagged_pdf


PathLike = Union[str, Path]

HEADING_NAMES = {"H1", "H2", "H3", "H4", "H5", "H6"}

# Text longer than this is body prose regardless of font size.
_MAX_HEADING_CHARS = 150


def _body_font_size(weighted_sizes: list[tuple[float, int]]) -> float:
    """Dominant font size — the mode weighted by text length."""
    counter: Counter = Counter()
    for size, weight in weighted_sizes:
        counter[round(size * 2) / 2] += max(weight, 1)
    if not counter:
        return 11.0
    return counter.most_common(1)[0][0]


def _heading_for_size(
    font_size: float, body_size: float, text_len: int = 0
) -> str:
    """Classify a line relative to the document's dominant body size.

    An absolute size table mis-tags every 11pt document as wall-to-wall
    headings; PDF/UA 7.4.2 then fails on level skips. Sizes within ~1.5pt
    of the body size are paragraphs; raw heading ranks are normalised to
    a legal sequence later by ``_normalize_heading_levels``.
    """
    if text_len > _MAX_HEADING_CHARS:
        return "P"
    if font_size < body_size + 1.5:
        return "P"
    ratio = font_size / max(body_size, 1.0)
    if ratio >= 1.8:
        return "H1"
    if ratio >= 1.5:
        return "H2"
    if ratio >= 1.3:
        return "H3"
    return "H4"


def _normalize_heading_levels(tags: list[StructureTag]) -> None:
    """Rewrite heading levels into a legal PDF/UA sequence in place.

    ISO 14289-1 7.4.2: the first heading is H1 and a heading may be at
    most one level deeper than the previous one. A stack keeps equal raw
    sizes at equal normalised levels (H3, H3 → H1, H1 — not H1, H2).
    """
    stack: list[tuple[int, int]] = []  # (raw level, normalised level)

    def walk(nodes: list[StructureTag]) -> None:
        for tag in nodes:
            if tag.name in HEADING_NAMES:
                raw = int(tag.name[1])
                while stack and stack[-1][0] >= raw:
                    stack.pop()
                norm = min(stack[-1][1] + 1 if stack else 1, 6)
                stack.append((raw, norm))
                tag.name = f"H{norm}"  # type: ignore[assignment]
            walk(tag.children)

    walk(tags)


def _bbox_from_fitz(rect: fitz.Rect, page: int) -> BoundingBox:
    return BoundingBox(
        x0=rect.x0,
        y0=rect.y0,
        x1=rect.x1,
        y1=rect.y1,
        page=page,
    )


def _is_artifact_region(y0: float, page_height: float) -> bool:
    """Top/bottom 8% of page treated as header/footer artifacts."""
    margin = page_height * 0.08
    return y0 < margin or y0 > page_height - margin


def _column_anchors(x_starts: list[float], page_width: float) -> list[float]:
    """Cluster line x-start positions into column anchors.

    Sorted unique starts whose mutual gap exceeds 12% of the page width
    become column anchors; fewer than two anchors means a single column.
    """
    if not x_starts:
        return []
    xs = sorted(x_starts)
    gap = max(page_width * 0.12, 40.0)
    anchors: list[float] = [xs[0]]
    for x in xs[1:]:
        if x - anchors[-1] > gap:
            anchors.append(x)
    return anchors


def _nearest_column(x0: float, anchors: list[float]) -> int:
    return min(range(len(anchors)), key=lambda i: abs(x0 - anchors[i]))


def _order_for_reading(
    items: list[tuple[fitz.Rect, StructureTag]],
    page_width: float,
    anchors: list[float],
) -> list[StructureTag]:
    """Order body items column-major when multi-column, else top-to-bottom."""
    if not items:
        return []
    if len(anchors) < 2:
        ordered = sorted(items, key=lambda it: (it[0].y0, it[0].x0))
        return [tag for _, tag in ordered]

    # Full-width items (e.g. a spanning title) read before the columns.
    span_threshold = page_width * 0.7

    def sort_key(item: tuple[fitz.Rect, StructureTag]):
        rect, _ = item
        if rect.width >= span_threshold:
            return (-1, rect.y0, rect.x0)
        return (_nearest_column(rect.x0, anchors), rect.y0, rect.x0)

    return [tag for _, tag in sorted(items, key=sort_key)]


def _structure_from_ocr(ocr: OCRResult) -> list[StructureTag]:
    body_size = _body_font_size(
        [(b.font_size or 11.0, len(b.text)) for b in ocr.blocks]
    )
    tags: list[StructureTag] = []
    for block in ocr.blocks:
        tag_name = _heading_for_size(
            block.font_size or 11.0, body_size, len(block.text)
        )
        tags.append(
            StructureTag(
                name=tag_name,  # type: ignore[arg-type]
                text=block.text,
                bbox=block.bbox,
            )
        )
    return tags


def _doc_body_size(doc: fitz.Document) -> float:
    """Length-weighted dominant span size across the whole document."""
    weighted: list[tuple[float, int]] = []
    for page in doc:
        for block in page.get_text("dict").get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = span.get("text", "").strip()
                    if text:
                        weighted.append((span.get("size", 11.0), len(text)))
    return _body_font_size(weighted)


def _match_description(
    alt_text: Optional[AltTextResult],
    page_index: int,
    img_idx: int,
    rect: fitz.Rect,
):
    """Find the alt-text description for an image placement.

    Prefer geometric matching: the alt-text agent may have enumerated a
    different working copy of the document (the orchestrator re-distills
    fonts through Ghostscript), so image indexes can drift while the
    placement rects stay put. Fall back to the (page, index) pair for
    descriptions that carry no bbox.
    """
    if alt_text is None:
        return None
    best = None
    best_dist = 24.0  # max total corner drift (PDF points) for a match
    for desc in alt_text.descriptions:
        if desc.page != page_index or desc.bbox is None:
            continue
        dist = (
            abs(desc.bbox.x0 - rect.x0)
            + abs(desc.bbox.y0 - rect.y0)
            + abs(desc.bbox.x1 - rect.x1)
            + abs(desc.bbox.y1 - rect.y1)
        )
        if dist < best_dist:
            best_dist = dist
            best = desc
    if best is not None:
        return best
    for desc in alt_text.descriptions:
        if desc.page == page_index and desc.image_index == img_idx:
            return desc
    return None


def _structure_from_born_digital(
    pdf_path: Path,
    alt_text: Optional[AltTextResult],
) -> tuple[list[StructureTag], list[str]]:
    """Build structure tree from born-digital text spans."""
    tags: list[StructureTag] = []
    warnings: list[str] = []

    with fitz.open(str(pdf_path)) as doc:
        body_size = _doc_body_size(doc)
        for page_index in range(doc.page_count):
            page = doc[page_index]
            page_height = page.rect.height
            page_dict = page.get_text("dict")

            table_rects: list[fitz.Rect] = []
            # Tables first
            try:
                tables = page.find_tables()
                if tables and tables.tables:
                    for table in tables.tables:
                        table_rects.append(fitz.Rect(table.bbox))
                        rows = table.extract()
                        if not rows:
                            continue
                        table_tag = StructureTag(name="Table", bbox=_bbox_from_fitz(fitz.Rect(table.bbox), page_index))
                        try:
                            row_objs = list(table.rows)
                        except (AttributeError, RuntimeError):
                            row_objs = []
                        for row_idx, row in enumerate(rows):
                            tr = StructureTag(name="TR")
                            cell_rects = (
                                row_objs[row_idx].cells
                                if row_idx < len(row_objs)
                                else []
                            )
                            for col_idx, cell in enumerate(row):
                                cell_text = str(cell or "").strip()
                                is_header = row_idx == 0
                                cell_bbox = None
                                if col_idx < len(cell_rects) and cell_rects[col_idx]:
                                    cell_bbox = _bbox_from_fitz(
                                        fitz.Rect(cell_rects[col_idx]), page_index
                                    )
                                cell_tag = StructureTag(
                                    name="TH" if is_header else "TD",  # type: ignore[arg-type]
                                    text=cell_text or None,
                                    bbox=cell_bbox,
                                    scope="Column" if is_header else None,
                                )
                                tr.children.append(cell_tag)
                            table_tag.children.append(tr)
                        tags.append(table_tag)
            except (AttributeError, RuntimeError):
                pass

            # Text blocks — collected at line granularity first so that
            # multi-column pages can be re-grouped and read column-by-column
            # instead of row-by-row (PyMuPDF merges side-by-side columns
            # into single blocks).
            block_lines: list[list[tuple[fitz.Rect, str, float]]] = []
            for block in page_dict.get("blocks", []):
                if block.get("type") != 0:
                    continue
                rect = fitz.Rect(block.get("bbox", (0, 0, 0, 0)))
                if any(rect.intersects(tr) for tr in table_rects):
                    continue
                lines: list[tuple[fitz.Rect, str, float]] = []
                for line in block.get("lines", []):
                    line_rect = fitz.Rect(line.get("bbox", (0, 0, 0, 0)))
                    parts: list[str] = []
                    size = 11.0
                    for span in line.get("spans", []):
                        parts.append(span.get("text", ""))
                        size = max(size, span.get("size", 11.0))
                    line_text = " ".join(parts).strip()
                    if line_text:
                        lines.append((line_rect, line_text, size))
                if lines:
                    block_lines.append(lines)

            anchors = _column_anchors(
                [lr.x0 for lines in block_lines for lr, _, _ in lines],
                page.rect.width,
            )
            multi_column = len(anchors) >= 2

            body_items: list[tuple[fitz.Rect, StructureTag]] = []

            def _emit_item(
                rect: fitz.Rect, text: str, max_size: float
            ) -> None:
                if _is_artifact_region(rect.y0, page_height):
                    tags.append(
                        StructureTag(
                            name="Artifact",
                            text=text,
                            bbox=_bbox_from_fitz(rect, page_index),
                        )
                    )
                    return
                body_items.append(
                    (
                        rect,
                        StructureTag(
                            name=_heading_for_size(  # type: ignore[arg-type]
                                max_size, body_size, len(text)
                            ),
                            text=text,
                            bbox=_bbox_from_fitz(rect, page_index),
                        ),
                    )
                )

            for lines in block_lines:
                if not multi_column:
                    rect = fitz.Rect(lines[0][0])
                    for lr, _, _ in lines[1:]:
                        rect |= lr
                    _emit_item(
                        rect,
                        " ".join(t for _, t, _ in lines),
                        max(s for _, _, s in lines),
                    )
                    continue
                # Split the block's lines by column, preserving line order
                # within each column group.
                groups: dict[int, list[tuple[fitz.Rect, str, float]]] = {}
                for lr, lt, ls in lines:
                    groups.setdefault(
                        _nearest_column(lr.x0, anchors), []
                    ).append((lr, lt, ls))
                for col_lines in groups.values():
                    rect = fitz.Rect(col_lines[0][0])
                    for lr, _, _ in col_lines[1:]:
                        rect |= lr
                    _emit_item(
                        rect,
                        " ".join(t for _, t, _ in col_lines),
                        max(s for _, _, s in col_lines),
                    )

            if multi_column and body_items:
                warnings.append(
                    f"Page {page_index + 1}: {len(anchors)}-column layout "
                    "detected; blocks ordered column-major for reading order."
                )
            tags.extend(
                _order_for_reading(body_items, page.rect.width, anchors)
            )

            # Images as figures
            img_idx = 0
            seen_xrefs: set = set()
            for img_info in page.get_images(full=True):
                xref = img_info[0]
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)
                rects = page.get_image_rects(xref)
                if not rects:
                    continue
                rect = rects[0]
                desc = _match_description(alt_text, page_index, img_idx, rect)
                img_idx += 1
                if desc is not None and desc.kind.value == "decorative":
                    tags.append(
                        StructureTag(
                            name="Artifact",
                            bbox=_bbox_from_fitz(rect, page_index),
                        )
                    )
                    continue
                tags.append(
                    StructureTag(
                        name="Figure",
                        alt_text=(desc.alt_text or None) if desc else None,
                        bbox=_bbox_from_fitz(rect, page_index),
                    )
                )

    return tags, warnings


def _check_reading_order(tags: list[StructureTag]) -> tuple[bool, list[str]]:
    warnings: list[str] = []
    headings: list[tuple[int, str]] = []
    for tag in tags:
        if tag.name in {"H1", "H2", "H3", "H4", "H5", "H6"} and tag.text:
            headings.append((int(tag.name[1]), tag.text[:40]))
    for i in range(1, len(headings)):
        prev_level, prev_text = headings[i - 1]
        curr_level, curr_text = headings[i]
        if curr_level > prev_level + 1:
            warnings.append(
                f"Reading order: '{curr_text}' (H{curr_level}) follows "
                f"'{prev_text}' (H{prev_level}) with a skipped level."
            )
    return len(warnings) == 0, warnings


def tag_document(
    pdf_path: PathLike,
    *,
    ocr_result: Optional[OCRResult] = None,
    alt_text: Optional[AltTextResult] = None,
    output_path: Optional[PathLike] = None,
    title: Optional[str] = None,
    lang: Optional[str] = None,
    use_llm: bool = False,
) -> TaggedDocument:
    """Write a tagged PDF and return its structure tree."""
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    if output_path is None:
        output_path = pdf_path.with_name(f"{pdf_path.stem}_tagged.pdf")
    output_path = Path(output_path)

    working_pdf = pdf_path
    _tmp_dir = tempfile.TemporaryDirectory(prefix="tagprep_")

    # Cipher-font Unicode recovery runs BEFORE Ghostscript: the original
    # file carries the true /W glyph widths the metric validators need
    # (pdfwrite rewrites them to substitute-font values), and pdfwrite
    # carries an existing /ToUnicode through to the substituted font.
    try:
        recovered = Path(_tmp_dir.name) / f"unicode_{pdf_path.name}"
        rec_report = recover_missing_unicode(
            working_pdf, recovered, use_llm=use_llm
        )
        if rec_report.fonts_fixed:
            working_pdf = recovered
    except Exception:
        pass

    # PDF/UA-1 7.21.4.1: every rendered font must be embedded. Re-distill
    # through Ghostscript when available; fillable forms (and docs left
    # unfixed when Ghostscript is absent) get surgical direct embedding
    # instead — it touches only the font objects, so /AcroForm survives.
    # Anything still unembedded is reported by the audit and the document
    # escalates instead of publishing.
    try:
        if find_unembedded_fonts(working_pdf) and not has_form_fields(
            working_pdf
        ):
            # pdfwrite may rebuild a simple WinAnsi font as a symbolic
            # subset with the encoding dropped; an explicit /ToUnicode
            # added now survives the rebuild (codes get remapped).
            prepped = Path(_tmp_dir.name) / f"enc_{pdf_path.name}"
            if ensure_simple_tounicode(working_pdf, prepped):
                working_pdf = prepped
            pre_gs = working_pdf
            candidate = Path(_tmp_dir.name) / pdf_path.name
            if embed_fonts(working_pdf, candidate) and not find_unembedded_fonts(
                candidate
            ):
                working_pdf = candidate
                # pdfwrite sometimes rebuilds an embedded subset without
                # its /ToUnicode; the pre-distill file is the oracle.
                patched = Path(_tmp_dir.name) / f"tu_{pdf_path.name}"
                if transfer_tounicode(pre_gs, candidate, patched):
                    working_pdf = patched
        if find_unembedded_fonts(working_pdf):
            direct = Path(_tmp_dir.name) / f"direct_{pdf_path.name}"
            if embed_fonts_direct(working_pdf, direct):
                working_pdf = direct
                tu_direct = Path(_tmp_dir.name) / f"tudirect_{pdf_path.name}"
                if ensure_simple_tounicode(working_pdf, tu_direct):
                    working_pdf = tu_direct
    except Exception:
        pass

    if ocr_result is not None:
        structure = _structure_from_ocr(ocr_result)
        extra_warnings: list[str] = []
    else:
        structure, extra_warnings = _structure_from_born_digital(
            working_pdf, alt_text
        )

    _normalize_heading_levels(structure)
    reading_ok, order_warnings = _check_reading_order(structure)
    all_warnings = extra_warnings + order_warnings

    tagged = TaggedDocument(
        source_pdf=str(pdf_path),
        output_pdf=str(output_path),
        structure=structure,
        reading_order_ok=reading_ok,
        reading_order_warnings=all_warnings,
    )

    write_tagged_pdf(working_pdf, tagged, output_path, title=title, lang=lang)
    _tmp_dir.cleanup()
    return tagged


__all__ = ["tag_document"]
