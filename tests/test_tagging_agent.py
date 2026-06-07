"""
Tests for Agent 3 — Tagging and tag writer.
"""

from __future__ import annotations

from pathlib import Path

import fitz
import pikepdf
import pytest

from agents.tagging_agent import tag_document
from models.schemas import StructureTag


def test_tag_document_creates_output(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    result = tag_document(born_digital_pdf, output_path=output)
    assert Path(result.output_pdf).exists()
    assert len(result.structure) > 0
    assert result.source_pdf == str(born_digital_pdf)


def test_tagged_pdf_has_structure_tree(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    result = tag_document(born_digital_pdf, output_path=output)
    with pikepdf.open(result.output_pdf) as pdf:
        assert "/StructTreeRoot" in pdf.Root
        assert pdf.Root["/MarkInfo"]["/Marked"] is True
        assert "/Lang" in pdf.Root


def test_tagged_pdf_has_title_metadata(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    result = tag_document(born_digital_pdf, output_path=output)
    with pikepdf.open(result.output_pdf) as pdf:
        with pdf.open_metadata() as meta:
            title = meta.get("{http://purl.org/dc/elements/1.1/}title", "")
            assert title


def test_structure_contains_headings_or_paragraphs(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    result = tag_document(born_digital_pdf, output_path=output)
    tag_names = {t.name for t in result.structure}
    assert tag_names & {"P", "H1", "H2", "H3", "H4", "H5", "H6"}


def test_tag_from_ocr_blocks(scanned_pdf, tmp_path, monkeypatch):
    from models.schemas import BoundingBox, OCRBlock, OCRResult

    ocr = OCRResult(
        source_pdf=str(scanned_pdf),
        blocks=[
            OCRBlock(
                text="Scanned heading",
                bbox=BoundingBox(x0=72, y0=100, x1=400, y1=120, page=0),
                confidence=0.95,
                font_size=18.0,
            ),
            OCRBlock(
                text="Body paragraph text.",
                bbox=BoundingBox(x0=72, y0=140, x1=500, y1=160, page=0),
                confidence=0.90,
                font_size=11.0,
            ),
        ],
        page_count=1,
        avg_confidence=0.92,
    )
    output = tmp_path / "ocr_tagged.pdf"
    result = tag_document(scanned_pdf, ocr_result=ocr, output_path=output)
    assert any(t.name in {"H1", "H2", "H3"} for t in result.structure)
    assert any(t.name in {"P", "H4", "H5", "H6"} for t in result.structure)


def test_tag_raises_for_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        tag_document(tmp_path / "nope.pdf")
