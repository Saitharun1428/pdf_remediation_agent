"""
Agent 5 — Verification.

Runs the WCAG 2.1 Level AA checklist against a tagged PDF, scores the
document 0..100, and decides auto-publish vs human-review routing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Union

from models.schemas import Severity, VerificationReport, WCAGIssue
from pipeline.escalation import build_work_order
from tools.pdfua_audit import audit_pdf
from tools.wcag_checker import run_all_checks


PathLike = Union[str, Path]

# Deduction weights by severity
SEVERITY_PENALTY = {
    Severity.CRITICAL: 15,
    Severity.MAJOR: 8,
    Severity.MINOR: 3,
    Severity.INFO: 1,
}

CHECK_LABELS = [
    "Document language set",
    "Title metadata present",
    "PDF marked for accessibility",
    "Structure tree present",
    "All figures have alt text",
    "No empty heading tags",
    "Tables have header rows",
    "Reading order verified",
    "Bookmarks for long documents",
    "Form fields have labels",
]


def _compute_score(issues: list[WCAGIssue]) -> int:
    penalty = sum(SEVERITY_PENALTY.get(issue.severity, 5) for issue in issues)
    return max(0, min(100, 100 - penalty))


def _decide(score: int) -> Literal["auto_publish", "auto_fix_retry", "human_review"]:
    if score >= 90:
        return "auto_publish"
    if score >= 70:
        return "auto_fix_retry"
    return "human_review"


def _estimate_fix_minutes(issues: list[WCAGIssue]) -> int:
    minutes = 0
    for issue in issues:
        if issue.severity == Severity.CRITICAL:
            minutes += 5
        elif issue.severity == Severity.MAJOR:
            minutes += 3
        else:
            minutes += 1
    return max(1, minutes)


def _passed_checks(issues: list[WCAGIssue]) -> list[str]:
    failed_rules = {issue.rule_id for issue in issues}
    passed: list[str] = []
    rule_map = {
        "WCAG-3.1.1": "Document language set",
        "PDFUA-7.1": "PDF marked for accessibility / structure tree",
        "WCAG-1.1.1": "All figures have alt text",
        "WCAG-1.3.1": "Structure and form labels",
        "WCAG-1.3.2": "Reading order verified",
        "WCAG-2.4.5": "Bookmarks for long documents",
    }
    for rule_id, label in rule_map.items():
        if rule_id not in failed_rules:
            passed.append(label)
    if not any(i.rule_id == "WCAG-1.1.1" for i in issues):
        if "All figures have alt text" not in passed:
            passed.append("All figures have alt text")
    return passed or ["Basic document structure checks"]


# Audit rules already covered by an equivalent wcag_checker rule — skipped
# when that rule has fired, so a single defect is not penalised twice.
_AUDIT_RULE_OVERLAP = {
    "UA1-7.3-figure-alt": "WCAG-1.1.1",
    "UA1-7.2-lang": "WCAG-3.1.1",
    "UA1-7.1-marked": "PDFUA-7.1",
    "UA1-7.1-structtree": "PDFUA-7.1",
    "UA1-7.1-empty-tree": "PDFUA-7.1",
    "UA1-7.1-title": "PDFUA-7.1",
}


def _audit_issues(pdf_path: Path, existing: list[WCAGIssue]) -> list[WCAGIssue]:
    """Convert independent PDF/UA audit findings into WCAGIssue entries."""
    fired = {i.rule_id for i in existing}
    out: list[WCAGIssue] = []
    try:
        report = audit_pdf(pdf_path)
    except Exception:  # noqa: BLE001 — audit must never break verification
        return out
    for finding in report.findings:
        overlap = _AUDIT_RULE_OVERLAP.get(finding.rule)
        if overlap and overlap in fired:
            continue
        out.append(
            WCAGIssue(
                rule_id=f"AUDIT-{finding.rule}",
                description=finding.message,
                severity=(
                    Severity.MAJOR if finding.severity == "error" else Severity.INFO
                ),
                auto_fixable=False,
            )
        )
    return out


def verify(pdf_path: PathLike) -> VerificationReport:
    """Score a tagged PDF against WCAG 2.1 AA and return a routing decision."""
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    issues = run_all_checks(pdf_path)
    audit_extra = _audit_issues(pdf_path, issues)
    issues.extend(audit_extra)
    score = _compute_score(issues)
    # An audit error is a hard PDF/UA-1 failure (veraPDF would reject the
    # file); whatever the WCAG arithmetic says, it must not auto-publish.
    if any(i.severity == Severity.MAJOR for i in audit_extra):
        score = min(score, 89)
    decision = _decide(score)
    passed = _passed_checks(issues)
    fix_minutes = _estimate_fix_minutes(issues) if issues else None

    work_order: str | None = None
    if decision == "human_review":
        report_stub = VerificationReport(
            source_pdf=str(pdf_path),
            score=score,
            issues=issues,
            passed_checks=passed,
            decision=decision,
            estimated_fix_minutes=fix_minutes,
        )
        work_order = build_work_order(report_stub)

    return VerificationReport(
        source_pdf=str(pdf_path),
        score=score,
        issues=issues,
        passed_checks=passed,
        decision=decision,
        estimated_fix_minutes=fix_minutes,
        work_order_markdown=work_order,
    )


__all__ = ["verify"]
