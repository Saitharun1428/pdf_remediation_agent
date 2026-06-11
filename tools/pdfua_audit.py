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

            # --- MCID / ParentTree content linking ---------------------------
            def _has_mcid_kid(elem) -> bool:
                kids = elem.get("/K", None)
                if kids is None:
                    return False
                items = list(kids) if isinstance(kids, pikepdf.Array) else [kids]
                for item in items:
                    if isinstance(item, int):
                        return True
                    if isinstance(item, pikepdf.Dictionary) and \
                            str(item.get("/Type", "")) == "/MCR":
                        return True
                return False

            mcid_linked = any(_has_mcid_kid(e) for e in elems)

            ptree = stroot.get("/ParentTree", None)
            ptree_entries = 0
            if ptree is not None:
                nums = ptree.get("/Nums", None)
                if nums is not None:
                    ptree_entries = len(nums) // 2

            if not mcid_linked:
                add(AuditFinding("UA1-7.1-mcid", "warning",
                                 "No structure element references marked "
                                 "content (MCIDs) — page content is not "
                                 "linked to the structure tree"))
            elif ptree is None or ptree_entries == 0:
                add(AuditFinding("UA1-7.1-parenttree", "error",
                                 "Structure elements reference MCIDs but "
                                 "/ParentTree is missing or empty"))

            # --- Tables: header cells and scope ------------------------------
            tables_without_th = 0
            th_without_scope = 0
            for elem in elems:
                if str(elem.get("/S", "")) != "/Table":
                    continue
                ths: list = []
                _walk_struct_elems(
                    elem,
                    lambda e: ths.append(e)
                    if str(e.get("/S", "")) == "/TH" else None,
                )
                if not ths:
                    tables_without_th += 1
                for th in ths:
                    attrs = th.get("/A", None)
                    if attrs is None or "/Scope" not in attrs:
                        th_without_scope += 1
            if tables_without_th:
                add(AuditFinding("UA1-7.5-table-th", "warning",
                                 f"{tables_without_th} table(s) have no TH "
                                 "header cells"))
            if th_without_scope:
                add(AuditFinding("UA1-7.5-th-scope", "warning",
                                 f"{th_without_scope} TH cell(s) lack a "
                                 "/Scope attribute"))

        # --- 7.21: fonts -------------------------------------------------------
        unembedded: set[str] = set()
        cid_without_map = 0
        type0_without_tounicode: set[str] = set()
        for obj in pdf.objects:
            try:
                if not isinstance(obj, pikepdf.Dictionary):
                    continue
                if (
                    str(obj.get("/Subtype", "")) == "/CIDFontType2"
                    and "/CIDToGIDMap" not in obj
                ):
                    cid_without_map += 1
                if str(obj.get("/Type", "")) != "/Font":
                    continue
                subtype = str(obj.get("/Subtype", ""))
                if subtype == "/Type3":
                    continue
                font = obj
                if subtype == "/Type0":
                    # Composite fonts have no standard encoding to fall
                    # back on: without /ToUnicode the text cannot be
                    # mapped to characters at all (veraPDF 7.21.7).
                    if "/ToUnicode" not in obj:
                        type0_without_tounicode.add(
                            str(obj.get("/BaseFont", "?")).lstrip("/")
                        )
                    descendants = obj.get("/DescendantFonts", None)
                    if descendants is None or len(descendants) == 0:
                        continue
                    font = descendants[0]
                elif subtype == "/TrueType":
                    # A simple TrueType font with neither an /Encoding
                    # nor a /ToUnicode map is symbolic-only: character
                    # codes cannot be mapped to Unicode (veraPDF 7.21.7).
                    if "/ToUnicode" not in obj and "/Encoding" not in obj:
                        type0_without_tounicode.add(
                            str(obj.get("/BaseFont", "?")).lstrip("/")
                        )
                fd = font.get("/FontDescriptor", None)
                if fd is None or not any(
                    key in fd
                    for key in ("/FontFile", "/FontFile2", "/FontFile3")
                ):
                    unembedded.add(str(font.get("/BaseFont", "?")).lstrip("/"))
            except Exception:
                continue
        if unembedded:
            add(AuditFinding("UA1-7.21-font-embed", "error",
                             "Font(s) used for rendering are not embedded: "
                             f"{sorted(unembedded)}"))
        if cid_without_map:
            add(AuditFinding("UA1-7.21-cidtogidmap", "error",
                             f"{cid_without_map} CIDFontType2 font(s) lack a "
                             "/CIDToGIDMap entry"))
        if type0_without_tounicode:
            add(AuditFinding("UA1-7.21-tounicode", "error",
                             "Font(s) lack a usable Unicode mapping "
                             "(no /ToUnicode; text is not extractable): "
                             f"{sorted(type0_without_tounicode)[:8]}"))

        # --- 7.4.2: heading level sequence ------------------------------------
        if stroot is not None:
            heading_levels: list[int] = []
            _walk_struct_elems(
                stroot,
                lambda e: heading_levels.append(
                    int(str(e.get("/S", ""))[2])
                )
                if str(e.get("/S", "")) in
                ("/H1", "/H2", "/H3", "/H4", "/H5", "/H6") else None,
            )
            heading_problems: list[str] = []
            if heading_levels and heading_levels[0] != 1:
                heading_problems.append(
                    f"first heading is H{heading_levels[0]}, not H1"
                )
            for i in range(1, len(heading_levels)):
                if heading_levels[i] > heading_levels[i - 1] + 1:
                    heading_problems.append(
                        f"H{heading_levels[i - 1]} is followed by "
                        f"H{heading_levels[i]} (skipped level)"
                    )
            if heading_problems:
                add(AuditFinding("UA1-7.4-headings", "error",
                                 "Heading levels violate ISO 14289-1 7.4.2: "
                                 + "; ".join(heading_problems[:5])))

        # --- 7.18: annotations -----------------------------------------------
        links_untagged = 0
        links_without_contents = 0
        pages_missing_tabs = 0
        for page in pdf.pages:
            annots = page.obj.get("/Annots", None)
            if annots is None or len(annots) == 0:
                continue
            relevant = [
                a for a in annots
                if str(a.get("/Subtype", "")) != "/Popup"
            ]
            if relevant and str(page.obj.get("/Tabs", "")) != "/S":
                pages_missing_tabs += 1
            for annot in relevant:
                if str(annot.get("/Subtype", "")) == "/Link":
                    if "/StructParent" not in annot:
                        links_untagged += 1
                    if not str(annot.get("/Contents", "")).strip():
                        links_without_contents += 1
        if links_untagged:
            add(AuditFinding("UA1-7.18-link-struct", "error",
                             f"{links_untagged} link annotation(s) are not "
                             "referenced from the structure tree "
                             "(missing /StructParent)"))
        if links_without_contents:
            add(AuditFinding("UA1-7.18-link-contents", "warning",
                             f"{links_without_contents} link annotation(s) "
                             "lack a /Contents alternate description"))
        if pages_missing_tabs:
            add(AuditFinding("UA1-7.18-tabs", "error",
                             f"{pages_missing_tabs} page(s) with annotations "
                             "lack /Tabs /S structure-based tab order"))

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
