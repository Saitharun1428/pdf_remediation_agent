"""
Shared pytest fixtures.

We build every test PDF in-memory with PyMuPDF so the test suite needs
zero sample files on disk and runs identically on CI.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import fitz  # PyMuPDF
import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_born_digital_page(doc: fitz.Document, text: str) -> None:
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 100), text, fontsize=11, fontname="helv")


def _make_two_column_page(doc: fitz.Document) -> None:
    """Build a page with many text spans in two distinct x-columns."""
    page = doc.new_page(width=612, height=792)
    for row in range(20):
        y = 72 + row * 32
        page.insert_text((72, y), "Left column text line here.", fontsize=10, fontname="helv")
        page.insert_text((322, y), "Right column text line here.", fontsize=10, fontname="helv")


def _make_scanned_page(doc: fitz.Document) -> None:
    """Page with a full-page image and NO text layer — i.e. a 'scan'."""
    page = doc.new_page(width=612, height=792)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 612, 792), False)
    pix.clear_with(220)  # light grey
    page.insert_image(page.rect, pixmap=pix)


def _make_form_page(doc: fitz.Document) -> None:
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 100), "Application Form", fontsize=14, fontname="helv")
    widget = fitz.Widget()
    widget.field_name = "applicant_name"
    widget.field_type = fitz.PDF_WIDGET_TYPE_TEXT
    widget.rect = fitz.Rect(72, 150, 400, 180)
    page.add_widget(widget)


# ---------------------------------------------------------------------------
# Fixtures: PDF factory functions returning Paths
# ---------------------------------------------------------------------------


PdfFactory = Callable[[], Path]


@pytest.fixture
def make_pdf(tmp_path: Path) -> Callable[[str, Callable[[fitz.Document], None]], Path]:
    """Generic factory: caller supplies a builder that mutates the doc."""
    counter = {"n": 0}

    def _factory(name: str, builder: Callable[[fitz.Document], None]) -> Path:
        counter["n"] += 1
        out = tmp_path / f"{counter['n']:02d}_{name}.pdf"
        doc = fitz.open()
        try:
            builder(doc)
            doc.save(str(out))
        finally:
            doc.close()
        return out

    return _factory


@pytest.fixture
def born_digital_pdf(make_pdf) -> Path:
    def builder(doc: fitz.Document) -> None:
        for _ in range(3):
            _make_born_digital_page(
                doc,
                "Chapter 1. This is a born-digital document with a real text layer. "
                "It should be classified as 'born_digital' and routed to the "
                "tagging pipeline. " * 4,
            )
    return make_pdf("born_digital", builder)


@pytest.fixture
def scanned_pdf(make_pdf) -> Path:
    def builder(doc: fitz.Document) -> None:
        for _ in range(2):
            _make_scanned_page(doc)
    return make_pdf("scanned", builder)


@pytest.fixture
def form_pdf(make_pdf) -> Path:
    def builder(doc: fitz.Document) -> None:
        _make_form_page(doc)
    return make_pdf("form", builder)


@pytest.fixture
def two_column_pdf(make_pdf) -> Path:
    def builder(doc: fitz.Document) -> None:
        for _ in range(2):
            _make_two_column_page(doc)
    return make_pdf("two_column", builder)


@pytest.fixture
def empty_pdf(make_pdf) -> Path:
    def builder(doc: fitz.Document) -> None:
        doc.new_page(width=612, height=792)  # blank
    return make_pdf("empty", builder)


@pytest.fixture(autouse=True)
def _no_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force every test to run with no Gemini key unless it opts in.

    Tests that want to exercise the LLM path must monkeypatch
    `tools.llm_client.is_available` themselves.
    """
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
