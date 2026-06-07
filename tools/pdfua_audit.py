"""
Independent PDF/UA structural audit.

Implements the machine-checkable subset of ISO 14289-1 (PDF/UA-1) rules,
deliberately **independent** of ``tools/wcag_checker.py`` so the pipeline is
not grading its own homework. Modeled on the corresponding veraPDF rules;
run real veraPDF in CI on machines where it is installable.

Each check returns an ``AuditFinding``; the audit passes only when no
finding has severity ``error``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Union

import pikepdf

PathLike = Union[str, Path]

# Standard structure types from PDF 1.7 spec (Table 333-338 subset).
STANDARD_STRUCT_TYPES = {
    "Document", "Part", "Art", "Sect", "Div", "BlockQuote", "Caption",
    "TOC", "TOCI", "Index", "NonStruct", "Private",
    "H", "H1", "H2", "H3", "H4", "H5", "H6", "P",
    "L", "LI", "Lbl", "LBody",
    "Table", "TR", "TH", "TD", "THead", "TBody", "TFoot",
    "Span", "Quote", "Note", "Reference", "BibEntry", "Code",
    "Link", "Annot", "Ruby", "RB", "RT", "RP", "Warichu", "WT", "WP",
    "Figure", "Formula", "Form",
}


@dataclass
class AuditFinding:
    rule: str          # short rule id, e.g. "UA1-7.1-title"
    severity: str      # "error" | "warning"
    message: str


@dataclass
class AuditReport:
    pdf_path: str
    findings: list[AuditFinding] = field(default_factory=list)

    @property
    def errors(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[AuditFinding]:
        return [f for f in self.findings if f.severity == "warning"]

    @property
    def passed(self) -> bool:
        return not self.errors


def _walk_struct_elems(node, visit, depth=0):
    """Recursively visit StructElem dictionaries under /K."""
    if depth > 200:  # cycle guard
        return
    kids = node.get("/K", None)
    if kids is None:
        return
    if isinstance(kids, pikepdf.Array):
        items = list(kids)
    else:
        items = [kids]
    for item in items:
        if isinstance(item, pikepdf.Dictionary) and item.get("/Type", None) is not None \
                and str(item.get("/Type")) == "/StructElem":
            visit(item)
            _walk_struct_elems(item, visit, depth + 1)
        elif isinstance(item, pikepdf.Dictionary) and "/S" in item:
            # StructElem without explicit /Type
            visit(item)
            _walk_struct_elems(item, visit, depth + 1)


def audit_pdf(pdf_path: PathLike) -> AuditReport:
    """Run all machine-checkable PDF/UA-1 structural rules against a PDF."""
    pdf_path = Path(pdf_path)
    report = AuditReport(pdf_path=str(pdf_path))
    add = report.findings.append

    with pikepdf.open(str(pdf_path)) as pdf:
        root = pdf.Root

        # --- 7.1: document-level requirements -------------------------------
        # Marked content flag
        markinfo = root.get("/MarkInfo", None)
        if markinfo is None or markinfo.get("/Marked", False) != True:  # noqa: E712
            add(AuditFinding("UA1-7.1-marked", "error",
                             "/MarkInfo /Marked true is missing"))

        # StructTreeRoot
        stroot = root.get("/StructTreeRoot", None)
        if stroot is None:
            add(AuditFinding("UA1-7.1-structtree", "error",
                             "/StructTreeRoot is missing"))

        # Natural language
        lang = root.get("/Lang", None)
        if lang is None or not str(lang).strip():
            add(AuditFinding("UA1-7.2-lang", "error",
                             "Catalog /Lang is missing or empty"))

        # Document title in XMP + DisplayDocTitle
        try:
            with pdf.open_metadata() as meta:
                title = meta.get("{http://purl.org/dc/elements/1.1/}title", "")
        except Exception:
            title = ""
        if not title:
            add(AuditFinding("UA1-7.1-title", "error",
                             "XMP dc:title is missing"))
        vp = root.get("/ViewerPreferences", None)
        if vp is None or vp.get("/DisplayDocTitle", False) != True:  # noqa: E712
            add(AuditFinding("UA1-7.1-displaydoctitle", "error",
                             "/ViewerPreferences /DisplayDocTitle true is missing"))

        # PDF/UA identifier in XMP
        try:
            with pdf.open_metadata() as meta:
                ua_part = meta.get("{http://www.aiim.org/pdfua/ns/id/}part", "")
        except Exception:
            ua_part = ""
        if not ua_part:
            add(AuditFinding("UA1-5-identifier", "warning",
                             "XMP pdfuaid:part identifier is missing"))

        # Encryption must not forbid assistive-technology extraction
        if pdf.is_encrypted:
            add(AuditFinding("UA1-7.1-encryption", "warning",
                             "Document is encrypted; verify accessibility "
                             "permission flag is set"))

        # --- structure tree integrity ---------------------------------------
        if stroot is not None:
            elems: list[pikepdf.Dictionary] = []
            _walk_struct_elems(stroot, elems.append)

            if not elems:
                add(AuditFinding("UA1-7.1-empty-tree", "error",
                                 "Structure tree contains no elements"))

            rolemap = stroot.get("/RoleMap", pikepdf.Dictionary())
            missing_parent = 0
            nonstandard: set[str] = set()
            figures_without_alt = 0
            for elem in elems:
                s = str(elem.get("/S", "")).lstrip("/")
                if s and s not in STANDARD_STRUCT_TYPES and f"/{s}" not in [
                    str(k) for k in rolemap.keys()
                ]:
                    nonstandard.add(s)
                if "/P" not in elem:
                    missing_parent += 1
                if s == "Figure" and not str(elem.get("/Alt", "")).strip():
                    figures_without_alt += 1

            if missing_parent:
                add(AuditFinding("UA1-7.1-parent", "error",
                                 f"{missing_parent} structure element(s) lack "
                                 "a /P parent reference"))
            if nonstandard:
                add(AuditFinding("UA1-7.1-rolemap", "error",
                                 "Non-standard structure types without RoleMap "
                                 f"mapping: {sorted(nonstandard)}"))
            if figures_without_alt:
                add(AuditFinding("UA1-7.3-figure-alt", "error",
                                 f"{figures_without_alt} Figure element(s) "
                                 "missing /Alt text"))

            # ParentTree linking content to structure
            if "/ParentTree" not in stroot:
                add(AuditFinding("UA1-7.1-parenttree", "warning",
                                 "/ParentTree is missing — page content is not "
                                 "linked to the structure tree (MCID tagging)"))

    return report


def format_report(report: AuditReport) -> str:
    lines = [f"PDF/UA audit — {Path(report.pdf_path).name}",
             "-" * 50]
    if not report.findings:
        lines.append("  All machine-checkable PDF/UA-1 rules passed.")
    for f in report.findings:
        lines.append(f"  [{f.severity.upper():7s}] {f.rule}: {f.message}")
    lines.append("-" * 50)
    lines.append(f"  result: {'PASS' if report.passed else 'FAIL'} "
                 f"({len(report.errors)} error(s), "
                 f"{len(report.warnings)} warning(s))")
    return "\n".join(lines)


__all__ = ["audit_pdf", "AuditReport", "AuditFinding", "format_report"]
