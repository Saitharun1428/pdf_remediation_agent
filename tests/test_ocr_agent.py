"""
Tests for Agent 2 — OCR + text extraction.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from agents.ocr_agent import LOW_CONFIDENCE_PAGE_RATIO_LIMIT, run_ocr
from models.schemas import OCRResult


# Fake Tesseract output: two words on one line, high confidence
_FAKE_TESS_DATA = {
    "level": [5, 5],
    "page_num": [1, 1],
    "block_num": [1, 1],
    "par_num": [1, 1],
    "line_num": [1, 1],
    "word_num": [1, 2],
    "left": [100, 200],
    "top": [100, 100],
    "width": [80, 60],
    "height": [20, 20],
    "conf": ["95", "92"],
    "text": ["Hello", "World"],
}


def _mock_image_to_data(*_args, **_kwargs):
    return _FAKE_TESS_DATA


def test_run_ocr_on_scanned_pdf(scanned_pdf, monkeypatch):
    monkeypatch.setattr("tools.tesseract_engine.is_available", lambda: True)
    monkeypatch.setattr(
        "tools.tesseract_engine.pytesseract.image_to_data",
        _mock_image_to_data,
    )

    result = run_ocr(scanned_pdf)
    assert isinstance(result, OCRResult)
    assert result.page_count == 2
    assert result.engine == "tesseract"
    assert result.avg_confidence >= 0.85
    assert result.escalated is False
    assert len(result.blocks) >= 2  # one line per page minimum
    assert any("Hello" in b.text for b in result.blocks)


def test_run_ocr_escalates_on_low_confidence(scanned_pdf, monkeypatch):
    low_conf_data = dict(_FAKE_TESS_DATA)
    low_conf_data["conf"] = ["50", "40"]

    monkeypatch.setattr("tools.tesseract_engine.is_available", lambda: True)
    monkeypatch.setattr(
        "tools.tesseract_engine.pytesseract.image_to_data",
        lambda *_a, **_k: low_conf_data,
    )

    result = run_ocr(scanned_pdf, confidence_threshold=0.85)
    assert result.escalated is True
    assert result.escalation_reason is not None
    assert result.low_confidence_page_ratio > LOW_CONFIDENCE_PAGE_RATIO_LIMIT


def test_run_ocr_raises_without_tesseract(scanned_pdf, monkeypatch):
    monkeypatch.setattr("tools.tesseract_engine.is_available", lambda: False)
    with pytest.raises(RuntimeError, match="Tesseract"):
        run_ocr(scanned_pdf)


def test_run_ocr_raises_for_missing_file(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("tools.tesseract_engine.is_available", lambda: True)
    with pytest.raises(FileNotFoundError):
        run_ocr(tmp_path / "nope.pdf")


def test_textract_engine_requires_credentials(scanned_pdf, monkeypatch):
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    with pytest.raises(RuntimeError, match="AWS"):
        run_ocr(scanned_pdf, engine="textract")


def test_ocr_blocks_have_pdf_coordinates(scanned_pdf, monkeypatch):
    monkeypatch.setattr("tools.tesseract_engine.is_available", lambda: True)
    monkeypatch.setattr(
        "tools.tesseract_engine.pytesseract.image_to_data",
        _mock_image_to_data,
    )

    result = run_ocr(scanned_pdf)
    block = result.blocks[0]
    assert block.bbox.page >= 0
    assert block.bbox.x1 > block.bbox.x0
    assert block.bbox.y1 > block.bbox.y0
    assert block.font_size is not None
