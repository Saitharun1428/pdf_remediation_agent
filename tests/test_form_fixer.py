"""
Tests for form-field remediation (tools/form_fixer.py) and the
form_pipeline route through the orchestrator.
"""

from __future__ import annotations

import fitz
import pikepdf
import pytest

from pipeline.orchestrator import run_pipeline
from tools.form_fixer import _humanise, fix_form_fields


def test_humanise_field_names():
    assert _humanise("applicant_name") == "Applicant name"
    assert _humanise("dateOfBirth") == "Date of birth"
    assert _humanise("SSN-last-4") == "Ssn last 4"


def test_fix_form_fields_adds_tooltips(form_pdf, tmp_path):
    out = tmp_path / "fixed.pdf"
    report = fix_form_fields(form_pdf, out)
    assert report.fields_total == 1
    assert report.tooltips_added == 1

    with pikepdf.open(str(out)) as pdf:
        fld = pdf.Root["/AcroForm"]["/Fields"][0]
        assert str(fld["/TU"]).strip()


def test_fix_form_fields_sets_tab_order(form_pdf, tmp_path):
    out = tmp_path / "fixed.pdf"
    report = fix_form_fields(form_pdf, out)
    assert report.tab_order_pages >= 1
    with pikepdf.open(str(out)) as pdf:
        assert pdf.pages[0]["/Tabs"] == pikepdf.Name("/S")


def test_existing_tooltip_is_preserved(form_pdf, tmp_path):
    # Pre-set a tooltip, then ensure the fixer doesn't overwrite it.
    pre = tmp_path / "pre.pdf"
    with pikepdf.open(str(form_pdf)) as pdf:
        fld = pdf.Root["/AcroForm"]["/Fields"][0]
        fld["/TU"] = pikepdf.String("Existing tooltip")
        pdf.save(str(pre))

    out = tmp_path / "fixed.pdf"
    report = fix_form_fields(pre, out)
    assert report.tooltips_added == 0
    with pikepdf.open(str(out)) as pdf:
        assert str(pdf.Root["/AcroForm"]["/Fields"][0]["/TU"]) == "Existing tooltip"


def test_nearby_label_used_as_tooltip(make_pdf, tmp_path):
    def _builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 168), "Full name:", fontsize=11, fontname="helv")
        widget = fitz.Widget()
        widget.field_name = "fld1"
        widget.field_type = fitz.PDF_WIDGET_TYPE_TEXT
        widget.rect = fitz.Rect(160, 150, 400, 175)
        page.add_widget(widget)

    pdf_path = make_pdf("labeled_form", _builder)
    out = tmp_path / "fixed.pdf"
    fix_form_fields(pdf_path, out)
    with pikepdf.open(str(out)) as pdf:
        tu = str(pdf.Root["/AcroForm"]["/Fields"][0]["/TU"])
        assert "Full name" in tu


def test_pipeline_form_route_runs_form_fix(form_pdf, tmp_path):
    output = tmp_path / "form_tagged.pdf"
    state = run_pipeline(form_pdf, use_llm=False, output_path=output)
    assert state.triage is not None
    assert state.triage.route_to == "form_pipeline"
    assert state.form_fix is not None
    assert state.form_fix.fields_total == 1
    assert state.form_fix.tooltips_added == 1
    assert state.tagged is not None

    # The final tagged output must keep the form fixes.
    with pikepdf.open(str(output)) as pdf:
        fld = pdf.Root["/AcroForm"]["/Fields"][0]
        assert str(fld["/TU"]).strip()
        assert "/StructTreeRoot" in pdf.Root
