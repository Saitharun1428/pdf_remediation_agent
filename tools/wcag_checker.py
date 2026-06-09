"""
WCAG 2.1 Level AA checker.

Each check returns a ``WCAGIssue`` or None if it passes. The Verification
Agent runs all checks, aggregates issues, computes a 0..100 score, and
returns a ``VerificationReport``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

import fitz  # PyMuPDF
import pikepdf

from models.schemas import Severity, WCAGIssue


PathLike = Union[str, Path]

HEADING_TAGS = {"H1", "H2", "H3", "H4", "H5", "H6"}


def _issue(
    rule_id: str,
    description: str,
    severity: Severity,
    *,
    page: Optional[int] = None,
    location_hint: Optional[str] = None,
    auto_fixable: bool = False,
) -> WCAGIssue:
    return WCAGIssue(
        rule_id=rule_id,
        description=description,
        severity=severity,
        page=page,
        location_hint=location_hint,
        auto_fixable=auto_fixable,
    )


def _check_document_language(pdf: pikepdf.Pdf) -> Optional[WCAGIssue]:
    root = pdf.Root
    lang = str(root.get("/Lang", "")).strip() if "/Lang" in root else ""
    if not lang:
        return _issue(
            "WCAG-3.1.1",
            "Document language is not set (/Lang missing from catalog).",
            Severity.CRITICAL,
            auto_fixable=True,
        )
    return None


def _check_title_metadata(pdf: pikepdf.Pdf) -> Optional[WCAGIssue]:
    info = pdf.docinfo
    title = ""
    if info and "/Title" in info:
        title = str(info["/Title"]).strip()
    if not title:
        return _issue(
            "PDFUA-7.1",
            "Document title metadata is missing or empty.",
            Severity.MAJOR,
            auto_fixable=True,
        )
    return None


def _check_marked(pdf: pikepdf.Pdf) -> Optional[WCAGIssue]:
    root = pdf.Root
    mark_info = root.get("/MarkInfo")
    if mark_info is None:
        return _issue(
            "PDFUA-7.1",
            "PDF is not marked for accessibility (/MarkInfo missing).",
            Severity.CRITICAL,
            auto_fixable=True,
        )
    marked = mark_info.get("/Marked", False)
    if not marked:
        return _issue(
            "PDFUA-7.1",
            "PDF /MarkInfo /Marked is not true — document lacks structure tags.",
            Severity.CRITICAL,
            auto_fixable=True,
        )
    return None


def _walk_struct_tree(node, issues: list[WCAGIssue], page_hint: int = 0) -> None:
    """Recursively walk a structure tree node and collect issues."""
    if node is None:
        return

    if isinstance(node, pikepdf.Array):
        for child in node:
            _walk_struct_tree(child, issues, page_hint)
        return

    if not isinstance(node, pikepdf.Dictionary):
        return

    s_type = str(node.get("/S", "")).lstrip("/")
    alt = str(node.get("/Alt", "")).strip() if "/Alt" in node else ""

    if s_type == "Figure":
        if not alt:
            issues.append(
                _issue(
                    "WCAG-1.1.1",
                    "Figure tag has empty or missing alt text.",
                    Severity.CRITICAL,
                    page=page_hint + 1,
                    location_hint=f"<Figure> on page {page_hint + 1}",
                    auto_fixable=True,
                )
            )
        elif len(alt) < 10:
            issues.append(
                _issue(
                    "WCAG-1.1.1",
                    f"Figure alt text is too generic: \"{alt[:40]}\"",
                    Severity.MAJOR,
                    page=page_hint + 1,
                    location_hint=f"<Figure> on page {page_hint + 1}",
                )
            )

    if s_type in HEADING_TAGS:
        actual_text = str(node.get("/ActualText", "")).strip()
        if not actual_text and not alt:
            # Try to get text from children
            kids = node.get("/K")
            has_content = kids is not None
            if not has_content:
                issues.append(
                    _issue(
                        "WCAG-1.3.1",
                        f"Empty {s_type} heading tag with no content.",
                        Severity.MAJOR,
                        page=page_hint + 1,
                        location_hint=f"<{s_type}>",
                    )
                )

    if s_type == "Table":
        # TH cells are nested Table -> TR -> TH, so search descendants —
        # not just direct children (real-corpus bug, Week 8).
        def _descendant_has_th(n, depth: int = 0) -> bool:
            if depth > 10 or not isinstance(n, pikepdf.Dictionary):
                return False
            if str(n.get("/S", "")).lstrip("/") == "TH":
                return True
            kids_ = n.get("/K")
            if kids_ is None:
                return False
            items = list(kids_) if isinstance(kids_, pikepdf.Array) else [kids_]
            return any(_descendant_has_th(i, depth + 1) for i in items)

        has_th = _descendant_has_th(node)
        if not has_th:
            issues.append(
                _issue(
                    "WCAG-1.3.1",
                    "Table has no tagged header row (<TH> elements).",
                    Severity.MAJOR,
                    page=page_hint + 1,
                    location_hint="<Table>",
                    auto_fixable=True,
                )
            )

    kids = node.get("/K")
    if kids is not None:
        if isinstance(kids, pikepdf.Array):
            for child in kids:
                _walk_struct_tree(child, issues, page_hint)
        else:
            _walk_struct_tree(kids, issues, page_hint)


def _check_structure_tree(pdf: pikepdf.Pdf) -> list[WCAGIssue]:
    issues: list[WCAGIssue] = []
    root = pdf.Root
    struct_root = root.get("/StructTreeRoot")
    if struct_root is None:
        issues.append(
            _issue(
                "PDFUA-7.1",
                "No structure tree (/StructTreeRoot) — document is untagged.",
                Severity.CRITICAL,
                auto_fixable=True,
            )
        )
        return issues

    kids = struct_root.get("/K")
    if kids is None:
        issues.append(
            _issue(
                "PDFUA-7.1",
                "Structure tree is empty.",
                Severity.CRITICAL,
            )
        )
        return issues

    if isinstance(kids, pikepdf.Array):
        for child in kids:
            _walk_struct_tree(child, issues)
    else:
        _walk_struct_tree(kids, issues)
    return issues


def _check_bookmarks(pdf_path: Path, page_count: int) -> Optional[WCAGIssue]:
    if page_count <= 9:
        return None
    with fitz.open(str(pdf_path)) as doc:
        toc = doc.get_toc()
        if not toc:
            return _issue(
                "WCAG-2.4.5",
                f"Document has {page_count} pages but no bookmarks/outline.",
                Severity.MINOR,
                auto_fixable=True,
            )
    return None


def _check_form_labels(pdf_path: Path) -> list[WCAGIssue]:
    issues: list[WCAGIssue] = []
    with fitz.open(str(pdf_path)) as doc:
        if not doc.is_form_pdf:
            return issues
        for page_index in range(doc.page_count):
            page = doc[page_index]
            try:
                widgets = list(page.widgets() or [])
            except Exception:
                continue
            for widget in widgets:
                label = (widget.field_label or "").strip()
                name = (widget.field_name or "").strip()
                if not label and not name:
                    issues.append(
                        _issue(
                            "WCAG-1.3.1",
                            "Form field has no associated label.",
                            Severity.CRITICAL,
                            page=page_index + 1,
                            location_hint=f"Field on page {page_index + 1}",
                            auto_fixable=True,
                        )
                    )
    return issues


def _check_reading_order(pdf: pikepdf.Pdf) -> Optional[WCAGIssue]:
    """Basic reading-order sanity: structure tree must exist and have content."""
    root = pdf.Root
    struct_root = root.get("/StructTreeRoot")
    if struct_root is None:
        return _issue(
            "WCAG-1.3.2",
            "Reading order cannot be verified — no structure tree.",
            Severity.CRITICAL,
        )
    return None


def run_all_checks(pdf_path: PathLike) -> list[WCAGIssue]:
    """Run every WCAG 2.1 AA check and return all issues found."""
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    issues: list[WCAGIssue] = []

    with pikepdf.open(str(pdf_path)) as pdf:
        for check_fn in (
            _check_document_language,
            _check_title_metadata,
            _check_marked,
            _check_reading_order,
        ):
            result = check_fn(pdf)
            if result is not None:
                issues.append(result)
        issues.extend(_check_structure_tree(pdf))

    with fitz.open(str(pdf_path)) as doc:
        page_count = doc.page_count

    bookmark_issue = _check_bookmarks(pdf_path, page_count)
    if bookmark_issue is not None:
        issues.append(bookmark_issue)

    issues.extend(_check_form_labels(pdf_path))
    return issues


__all__ = ["run_all_checks"]
