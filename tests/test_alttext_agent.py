"""
Tests for Agent 4 — Alt Text.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import fitz
import pytest

from agents import alttext_agent
from agents.alttext_agent import describe_images
from models.schemas import ImageKind
from tools import llm_client


def _make_pdf_with_image(tmp_path: Path) -> Path:
    out = tmp_path / "with_image.pdf"
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 72), "The chart below shows enrollment data.", fontsize=11, fontname="helv")
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 300, 200), False)
    pix.clear_with(80)
    page.insert_image(fitz.Rect(72, 100, 372, 300), pixmap=pix)
    page.insert_text((72, 320), "Engineering grew 40% over five years.", fontsize=11, fontname="helv")
    doc.save(str(out))
    doc.close()
    return out


def test_describe_images_heuristic_no_key(tmp_path):
    pdf = _make_pdf_with_image(tmp_path)
    result = describe_images(pdf, use_llm=False)
    assert result.source_pdf == str(pdf)
    assert len(result.descriptions) >= 1
    assert result.total_input_tokens == 0


def test_heuristic_detects_chart_context(tmp_path):
    pdf = _make_pdf_with_image(tmp_path)
    result = describe_images(pdf, use_llm=False)
    desc = result.descriptions[0]
    assert desc.surrounding_context_used is True
    assert desc.kind in (ImageKind.GRAPH_CHART, ImageKind.PHOTOGRAPH, ImageKind.DIAGRAM)


def test_describe_images_raises_for_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        describe_images(tmp_path / "nope.pdf")


def test_llm_path_used_when_available(tmp_path, monkeypatch):
    pdf = _make_pdf_with_image(tmp_path)
    monkeypatch.setattr(llm_client, "is_available", lambda: True)

    fake_response = MagicMock()
    fake_response.text = '{"kind": "graph_chart", "alt_text": "Bar chart of enrollment.", "mathml": null}'
    fake_response.input_tokens = 500
    fake_response.output_tokens = 50
    fake_response.cost_usd = 0.001

    monkeypatch.setattr(
        llm_client,
        "complete",
        lambda **kw: fake_response,
    )

    result = describe_images(pdf, use_llm=True)
    assert result.descriptions[0].kind == ImageKind.GRAPH_CHART
    assert "enrollment" in result.descriptions[0].alt_text.lower()
    assert result.total_input_tokens == 500


def test_llm_failure_falls_back_to_heuristic(tmp_path, monkeypatch):
    pdf = _make_pdf_with_image(tmp_path)
    monkeypatch.setattr(llm_client, "is_available", lambda: True)

    def _boom(**kw):
        raise RuntimeError("API down")

    monkeypatch.setattr(llm_client, "complete", _boom)
    result = describe_images(pdf, use_llm=True)
    assert len(result.descriptions) >= 1
    assert result.total_input_tokens == 0
