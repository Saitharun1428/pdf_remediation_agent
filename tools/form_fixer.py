"""
Form field remediation.

Makes AcroForm fields screen-reader friendly:

- every field gets a /TU tooltip (the accessible name read by AT),
  derived from the field's label, nearby page text, or a humanised
  version of its field name
- every page with annotations gets /Tabs /S (logical tab order follows
  the structure tree rather than annotation insertion order)

This is the form-specific half of the form_pipeline route; generic
structure tagging is still handled by the tagging agent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Union

import fitz  # PyMuPDF
import pikepdf
from pikepdf import Name, String

PathLike = Union[str, Path]

# Max distance (points) when hunting for a visual label near a field.
_LABEL_SEARCH_MARGIN = 160


@dataclass
class FormFixReport:
    source_pdf: str
    output_pdf: str
    fields_total: int = 0
    tooltips_added: int = 0
    tab_order_pages: int = 0
    field_names: list[str] = field(default_factory=list)


def _humanise(field_name: str) -> str:
    """'applicant_name' -> 'Applicant name'; 'dateOfBirth' -> 'Date of birth'."""
    s = field_name.replace("_", " ").replace("-", " ")
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return (s[:1].upper() + s[1:].lower()) if s else ""


def _nearby_label(page: fitz.Page, rect: fitz.Rect) -> str:
    """Find the closest text to the left of / above a field rect."""
    left_words: list[tuple[float, float, str]] = []   # (x0, dist, text)
    above_words: list[tuple[float, float, str]] = []
    for x0, y0, x1, y1, text, *_ in page.get_text("words"):
        text = text.strip()
        if not text:
            continue
        wrect = fitz.Rect(x0, y0, x1, y1)
        same_line = abs((wrect.y0 + wrect.y1) / 2 - (rect.y0 + rect.y1) / 2) < 8
        if same_line and 0 <= rect.x0 - wrect.x1 <= _LABEL_SEARCH_MARGIN:
            left_words.append((wrect.x0, rect.x0 - wrect.x1, text))
        elif abs(wrect.x0 - rect.x0) < 40 and 0 <= rect.y0 - wrect.y1 <= 24:
            above_words.append((wrect.x0, rect.y0 - wrect.y1, text))

    words = left_words or above_words
    if not words:
        return ""
    # Join words in visual (left-to-right) order to form the label phrase.
    words.sort(key=lambda w: w[0])
    return " ".join(t for _, _, t in words)[:120].strip(" :*")


def fix_form_fields(source_pdf: PathLike, output_pdf: PathLike) -> FormFixReport:
    """Add /TU tooltips to every AcroForm field and /Tabs /S to pages."""
    source_pdf = Path(source_pdf)
    output_pdf = Path(output_pdf)
    report = FormFixReport(source_pdf=str(source_pdf), output_pdf=str(output_pdf))

    # Pass 1 (PyMuPDF): gather accessible names per field.
    tooltips: dict[str, str] = {}
    with fitz.open(str(source_pdf)) as doc:
        for page in doc:
            try:
                widgets = list(page.widgets() or [])
            except Exception:
                continue
            for w in widgets:
                name = (w.field_name or "").strip()
                if not name:
                    continue
                report.fields_total += 1
                report.field_names.append(name)
                label = (w.field_label or "").strip()
                if not label:
                    label = _nearby_label(page, fitz.Rect(w.rect))
                if not label:
                    label = _humanise(name)
                tooltips[name] = label

    # Pass 2 (pikepdf): write /TU and page /Tabs.
    with pikepdf.open(str(source_pdf)) as pdf:
        acroform = pdf.Root.get("/AcroForm", None)
        if acroform is not None:
            for fld in acroform.get("/Fields", []):
                name = str(fld.get("/T", "")).strip()
                if not name:
                    continue
                if "/TU" not in fld and name in tooltips and tooltips[name]:
                    fld["/TU"] = String(tooltips[name])
                    report.tooltips_added += 1

        for page in pdf.pages:
            if "/Annots" in page and page.get("/Tabs", None) != Name("/S"):
                page["/Tabs"] = Name("/S")
                report.tab_order_pages += 1

        pdf.save(str(output_pdf))

    return report


__all__ = ["fix_form_fields", "FormFixReport"]
