"""
Agent 3 — Structure Tagging.

Accepts either an OCRResult (from Agent 2) or a born-digital PDF directly,
and produces a fully tagged PDF (PDF/UA-compatible) with logical structure.
"""

from __future__ import annotations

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
from tools.tag_writer import write_tagged_pdf


PathLike = Union[str, Path]

HEADING_LEVELS = [
    ("H1", 18.0),
    ("H2", 16.0),
    ("H3", 14.0),
    ("H4", 12.0),
    ("H5", 11.0),
    ("H6", 10.0),
]


def _heading_for_size(font_size: float) -> str:
    for tag, threshold in HEADING_LEVELS:
        if font_size >= threshold:
            return tag
    return "P"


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
    tags: list[StructureTag] = []
    for block in ocr.blocks:
        tag_name = _heading_for_size(block.font_size or 11.0)
        tags.append(
            StructureTag(
                name=tag_name,  # type: ignore[arg-type]
                text=block.text,
                bbox=block.bbox,
            )
        )
    return tags


def _structure_from_born_digital(
    pdf_path: Path,
    alt_text: Optional[AltTextResult],
) -> tuple[list[StructureTag], list[str]]:
    """Build structure tree from born-digital text spans."""
    tags: list[StructureTag] = []
    warnings: list[str] = []
    alt_map: dict[tuple[int, int], str] = {}
    if alt_text:
        for desc in alt_text.descriptions:
            alt_map[(desc.page, desc.image_index)] = desc.alt_text

    with fitz.open(str(pdf_path)) as doc:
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
                            name=_heading_for_size(max_size),  # type: ignore[arg-type]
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
            for img_info in page.get_images(full=True):
                xref = img_info[0]
                rects = page.get_image_rects(xref)
                if not rects:
                    continue
                rect = rects[0]
                alt = alt_map.get((page_index, img_idx), "")
                if alt_text:
                    for desc in alt_text.descriptions:
                        if desc.page == page_index and desc.image_index == img_idx:
                            if desc.kind.value == "decorative":
                                tags.append(
                                    StructureTag(
                                        name="Artifact",
                                        bbox=_bbox_from_fitz(rect, page_index),
                                    )
                                )
                                img_idx += 1
                                continue
                            alt = desc.alt_text
                            break
                tags.append(
                    StructureTag(
                        name="Figure",
                        alt_text=alt or None,
                        bbox=_bbox_from_fitz(rect, page_index),
                    )
                )
                img_idx += 1

    # Reading order check: headings should not decrease then increase drastically
    heading_nums = []
    for tag in tags:
        if tag.name in {"H1", "H2", "H3", "H4", "H5", "H6"}:
            heading_nums.append(int(tag.name[1]))
    if heading_nums:
        for i in range(1, len(heading_nums)):
            if heading_nums[i] > heading_nums[i - 1] + 1:
                warnings.append(
                    f"Heading level jumps from H{heading_nums[i-1]} to H{heading_nums[i]}"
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
) -> TaggedDocument:
    """Write a tagged PDF and return its structure tree."""
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    if output_path is None:
        output_path = pdf_path.with_name(f"{pdf_path.stem}_tagged.pdf")
    output_path = Path(output_path)

    if ocr_result is not None:
        structure = _structure_from_ocr(ocr_result)
        extra_warnings: list[str] = []
    else:
        structure, extra_warnings = _structure_from_born_digital(pdf_path, alt_text)

    reading_ok, order_warnings = _check_reading_order(structure)
    all_warnings = extra_warnings + order_warnings

    tagged = TaggedDocument(
        source_pdf=str(pdf_path),
        output_pdf=str(output_path),
        structure=structure,
        reading_order_ok=reading_ok,
        reading_order_warnings=all_warnings,
    )

    write_tagged_pdf(pdf_path, tagged, output_path, title=title, lang=lang)
    return tagged


__all__ = ["tag_document"]
