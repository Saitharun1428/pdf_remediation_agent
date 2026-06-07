"""
Tests for the independent PDF/UA structural audit (tools/pdfua_audit.py).
"""

from __future__ import annotations

import pikepdf
import pytest

import fitz

from agents.tagging_agent import tag_document
from tools.pdfua_audit import audit_pdf


@pytest.fixture
def with_image_pdf(make_pdf):
    def _builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 80), "Document With Image", fontsize=16, fontname="helv")
        page.insert_text((72, 120), "Some paragraph text near the image.", fontsize=11,
                         fontname="helv")
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 150), False)
        pix.clear_with(128)
        page.insert_image(fitz.Rect(72, 150, 272, 300), pixmap=pix)

    return make_pdf("with_image", _builder)


def test_untagged_pdf_fails_audit(born_digital_pdf):
    report = audit_pdf(born_digital_pdf)
    assert not report.passed
    rules = {f.rule for f in report.errors}
    assert "UA1-7.1-marked" in rules
    assert "UA1-7.1-structtree" in rules


def test_tagged_pdf_passes_audit(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(born_digital_pdf, output_path=output)
    report = audit_pdf(output)
    assert report.passed, [f.message for f in report.errors]


def test_tagged_pdf_has_parent_refs(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(born_digital_pdf, output_path=output)
    report = audit_pdf(output)
    assert not any(f.rule == "UA1-7.1-parent" for f in report.findings)


def test_tagged_pdf_sets_display_doc_title(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(born_digital_pdf, output_path=output)
    with pikepdf.open(str(output)) as pdf:
        vp = pdf.Root["/ViewerPreferences"]
        assert vp["/DisplayDocTitle"] == True  # noqa: E712


def test_tagged_pdf_has_pdfua_identifier(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(born_digital_pdf, output_path=output)
    with pikepdf.open(str(output)) as pdf:
        with pdf.open_metadata() as meta:
            assert meta.get("{http://www.aiim.org/pdfua/ns/id/}part") == "1"


def test_figure_without_alt_fails_audit(with_image_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(with_image_pdf, output_path=output)
    report = audit_pdf(output)
    # No alt-text agent ran, so any Figure element must be flagged.
    figure_rules = [f for f in report.errors if f.rule == "UA1-7.3-figure-alt"]
    has_figure = False
    with pikepdf.open(str(output)) as pdf:
        from tools.pdfua_audit import _walk_struct_elems

        elems: list = []
        _walk_struct_elems(pdf.Root["/StructTreeRoot"], elems.append)
        has_figure = any(str(e.get("/S", "")) == "/Figure" for e in elems)
    if has_figure:
        assert figure_rules, "Figure without /Alt must fail the audit"


def test_artifact_nodes_excluded_from_structure_tree(with_image_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(with_image_pdf, output_path=output)
    report = audit_pdf(output)
    assert not any(f.rule == "UA1-7.1-rolemap" for f in report.findings)
