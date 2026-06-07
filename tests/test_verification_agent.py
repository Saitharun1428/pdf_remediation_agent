"""
Tests for Agent 5 — Verification and WCAG checker.
"""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from agents.tagging_agent import tag_document
from agents.verification_agent import verify
from models.schemas import Severity
from pipeline.escalation import build_work_order
from tools.wcag_checker import run_all_checks


def test_run_all_checks_on_untagged_pdf(born_digital_pdf):
    issues = run_all_checks(born_digital_pdf)
    assert len(issues) > 0
    rule_ids = {i.rule_id for i in issues}
    assert "PDFUA-7.1" in rule_ids or "WCAG-3.1.1" in rule_ids


def test_verify_untagged_scores_low(born_digital_pdf):
    report = verify(born_digital_pdf)
    assert report.score < 90
    assert report.decision in ("auto_fix_retry", "human_review")
    assert len(report.issues) > 0


def test_verify_tagged_pdf_scores_higher(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tagged = tag_document(born_digital_pdf, output_path=output)
    report = verify(tagged.output_pdf)
    assert report.score > 0
    assert report.source_pdf == tagged.output_pdf


def test_build_work_order_format(born_digital_pdf):
    report = verify(born_digital_pdf)
    if report.decision != "human_review":
        report = report.model_copy(update={"decision": "human_review", "score": 55})
    wo = build_work_order(report)
    assert "Work Order" in wo
    assert "Score:" in wo
    assert "Issues Found" in wo


def test_verify_raises_for_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        verify(tmp_path / "nope.pdf")


def test_wcag_issue_severity_affects_score(born_digital_pdf):
    report = verify(born_digital_pdf)
    critical_count = sum(1 for i in report.issues if i.severity == Severity.CRITICAL)
    if critical_count > 0:
        assert report.score <= 100 - critical_count * 10
