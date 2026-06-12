"""
Direct (AcroForm-safe) font embedding — tools/font_embedder.embed_fonts_direct.

The Ghostscript re-distill cannot run on fillable forms because pdfwrite
drops /AcroForm. The direct embedder writes a subset of a
metric-compatible substitute (Liberation/Carlito) straight into the
existing FontDescriptor, so the field tree survives and veraPDF
7.21.4.1 is satisfied.

Tests skip when no substitute fonts are installed (they live in
``.localtools/fonts`` or ``EMBED_FONT_DIR``), mirroring how the suite
treats Ghostscript/Tesseract/veraPDF.
"""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest

pikepdf = pytest.importorskip("pikepdf")

from agents.tagging_agent import tag_document
from agents.verification_agent import verify
from tools.font_embedder import (
    embed_fonts_direct,
    find_substitute_font,
    find_unembedded_fonts,
    has_form_fields,
)

_HAS_FONTS = find_substitute_font("Helvetica") is not None

needs_fonts = pytest.mark.skipif(
    not _HAS_FONTS, reason="substitute fonts not installed"
)


# --- substitute lookup -----------------------------------------------------------


@needs_fonts
@pytest.mark.parametrize(
    "base_font, expected_stem",
    [
        ("Helvetica", "LiberationSans-Regular"),
        ("Helvetica-Bold", "LiberationSans-Bold"),
        ("Helvetica-BoldOblique", "LiberationSans-BoldItalic"),
        ("Arial,Italic", "LiberationSans-Italic"),
        ("ABCDEF+Arial-BoldMT", "LiberationSans-Bold"),
        ("Times-Roman", "LiberationSerif-Regular"),
        ("TimesNewRomanPSMT", "LiberationSerif-Regular"),
        ("Courier", "LiberationMono-Regular"),
    ],
)
def test_substitute_lookup(base_font, expected_stem):
    found = find_substitute_font(base_font)
    assert found is not None and found.stem == expected_stem


def test_no_substitute_for_unknown_or_symbolic():
    assert find_substitute_font("SomeCorporateFont") is None
    assert find_substitute_font("Symbol") is None
    assert find_substitute_font("ZapfDingbats") is None


# --- direct embedding ------------------------------------------------------------


@needs_fonts
def test_direct_embed_fixes_font_and_keeps_acroform(form_pdf, tmp_path):
    assert find_unembedded_fonts(form_pdf) == ["Helvetica"]
    out = tmp_path / "embedded.pdf"
    fixed = embed_fonts_direct(form_pdf, out)
    assert fixed == ["Helvetica"]
    assert find_unembedded_fonts(out) == []
    assert has_form_fields(out)
    with pikepdf.open(str(out)) as pdf:
        fields = pdf.Root["/AcroForm"]["/Fields"]
        assert len(fields) >= 1


@needs_fonts
def test_direct_embed_writes_metric_compatible_widths(form_pdf, tmp_path):
    out = tmp_path / "embedded.pdf"
    embed_fonts_direct(form_pdf, out)
    with pikepdf.open(str(out)) as pdf:
        font = next(
            obj
            for obj in pdf.objects
            if isinstance(obj, pikepdf.Dictionary)
            and str(obj.get("/Type", "")) == "/Font"
        )
        assert str(font["/Subtype"]) == "/TrueType"
        assert str(font["/Encoding"]) == "/WinAnsiEncoding"
        descriptor = font["/FontDescriptor"]
        assert "/FontFile2" in descriptor
        # Liberation Sans carries Helvetica's metrics: space = 278/1000,
        # the canonical Helvetica AFM advance.
        widths = font["/Widths"]
        first = int(font["/FirstChar"])
        assert int(widths[32 - first]) == 278


@needs_fonts
def test_direct_embed_preserves_existing_widths(make_pdf, tmp_path):
    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 100), "Hello widths", fontsize=12, fontname="helv")

    src = make_pdf("widths", builder)
    custom = tmp_path / "custom_widths.pdf"
    with pikepdf.open(str(src)) as pdf:
        font = next(
            obj
            for obj in pdf.objects
            if isinstance(obj, pikepdf.Dictionary)
            and str(obj.get("/Type", "")) == "/Font"
        )
        font["/FirstChar"] = 32
        font["/LastChar"] = 32
        font["/Widths"] = pikepdf.Array([999])
        pdf.save(str(custom))

    out = tmp_path / "embedded.pdf"
    assert embed_fonts_direct(custom, out)
    with pikepdf.open(str(out)) as pdf:
        font = next(
            obj
            for obj in pdf.objects
            if isinstance(obj, pikepdf.Dictionary)
            and str(obj.get("/Type", "")) == "/Font"
        )
        # Existing /Widths are the layout ground truth — untouched.
        assert int(font["/Widths"][0]) == 999
        assert "/FontFile2" in font["/FontDescriptor"]


def test_direct_embed_leaves_unknown_fonts_alone(make_pdf, tmp_path, monkeypatch):
    # No substitute -> nothing written, caller keeps the original file
    # and the audit escalates.
    monkeypatch.setenv("EMBED_FONT_DIR", str(tmp_path / "nonexistent"))

    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 100), "Hi", fontsize=12, fontname="helv")

    src = make_pdf("plain", builder)
    out = tmp_path / "never_written.pdf"
    import tools.font_embedder as fe

    monkeypatch.setattr(fe, "_font_dirs", lambda: [])
    assert embed_fonts_direct(src, out) == []
    assert not out.exists()


# --- pipeline integration --------------------------------------------------------


@needs_fonts
def test_form_document_now_auto_publishes(form_pdf, tmp_path):
    # The reason this feature exists: a fillable form with an unembedded
    # Base-14 font used to be a guaranteed human escalation.
    output = tmp_path / "tagged.pdf"
    tag_document(form_pdf, output_path=output)
    assert find_unembedded_fonts(output) == []
    with pikepdf.open(str(output)) as pdf:
        acro = pdf.Root.get("/AcroForm", None)
        assert acro is not None and len(acro.get("/Fields", [])) >= 1
        assert "/StructTreeRoot" in pdf.Root
    report = verify(output)
    assert report.decision == "auto_publish"


@needs_fonts
def test_direct_embed_is_gs_fallback_for_non_forms(make_pdf, tmp_path, monkeypatch):
    # When Ghostscript is unavailable, non-form documents fall through to
    # the direct embedder instead of escalating.
    import agents.tagging_agent as ta

    monkeypatch.setattr(ta, "embed_fonts", lambda *a, **k: False)

    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 100), "Plain document", fontsize=14, fontname="helv")
        page.insert_text((72, 140), "Body text.", fontsize=11, fontname="helv")

    src = make_pdf("nogs", builder)
    output = tmp_path / "tagged.pdf"
    tag_document(src, output_path=output)
    assert find_unembedded_fonts(output) == []


@needs_fonts
def test_rendered_text_survives(form_pdf, tmp_path):
    out = tmp_path / "embedded.pdf"
    embed_fonts_direct(form_pdf, out)
    with fitz.open(str(out)) as doc:
        text = doc[0].get_text()
        assert "Application Form" in text
        pix = doc[0].get_pixmap(dpi=72)
        # the page must not render blank
        assert any(b != 255 for b in pix.samples)
