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
                        for row_idx, row in enumerate(rows):
                            tr = StructureTag(name="TR")
                            for col_idx, cell in enumerate(row):
                                cell_text = str(cell or "").strip()
                                cell_tag = StructureTag(
                                    name="TH" if row_idx == 0 else "TD",  # type: ignore[arg-type]
                                    text=cell_text or None,
                                )
                                tr.children.append(cell_tag)
                            table_tag.children.append(tr)
                        tags.append(table_tag)
            except (AttributeError, RuntimeError):
                pass

            # Text blocks
            for block in page_dict.get("blocks", []):
                if block.get("type") != 0:
                    continue
                bbox = block.get("bbox", (0, 0, 0, 0))
                rect = fitz.Rect(bbox)
                if any(rect.intersects(tr) for tr in table_rects):
                    continue

                text_parts: list[str] = []
                max_size = 11.0
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        text_parts.append(span.get("text", ""))
                        max_size = max(max_size, span.get("size", 11.0))
                text = " ".join(text_parts).strip()
                if not text:
                    continue

                if _is_artifact_region(rect.y0, page_height):
                    tags.append(
                        StructureTag(
                            name="Artifact",
                            text=text,
                            bbox=_bbox_from_fitz(rect, page_index),
                        )
                    )
                    continue

                tag_name = _heading_for_size(max_size)
                tags.append(
                    StructureTag(
                        name=tag_name,  # type: ignore[arg-type]
                        text=text,
                        bbox=_bbox_from_fitz(rect, page_index),
                    )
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

    write_tagged_pdf(pdf_path, tagged, output_path)
    return tagged


__all__ = ["tag_document"]
