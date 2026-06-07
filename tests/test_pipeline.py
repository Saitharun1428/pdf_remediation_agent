"""
Tests for pipeline orchestrator (full chain: triage + OCR + alt text + tagging + verify).
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from models.schemas import (
    AltTextResult,
    DocType,
    OCRResult,
    RouteTo,
    TaggedDocument,
    TriageResult,
    VerificationReport,
)
from pipeline.orchestrator import run_pipeline


def _fake_triage_ocr_route(*_a, **_k):
    return TriageResult(
        doc_type=DocType.SCANNED_IMAGE,
        complexity_score=3,
        has_tables=False,
        has_images=True,
        is_multi_column=False,
        estimated_processing_time="8s",
        route_to=RouteTo.OCR_PIPELINE,
        page_count=1,
        scan_confidence=0.9,
    )


def _fake_triage_tag_route(*_a, **_k):
    return TriageResult(
        doc_type=DocType.BORN_DIGITAL,
        complexity_score=2,
        has_tables=False,
        has_images=False,
        is_multi_column=False,
        estimated_processing_time="2s",
        route_to=RouteTo.TAG_PIPELINE,
        page_count=1,
        scan_confidence=0.1,
    )


def _fake_ocr_ok(*_a, **_k):
    return OCRResult(
        source_pdf="test.pdf",
        blocks=[],
        page_count=1,
        avg_confidence=0.95,
        low_confidence_page_ratio=0.0,
        escalated=False,
    )


def _fake_alt_text(*_a, **_k):
    return AltTextResult(source_pdf="test.pdf", descriptions=[])


def _fake_tagged(*_a, **kw):
    out = kw.get("output_path", "test_tagged.pdf")
    return TaggedDocument(
        source_pdf="test.pdf",
        output_pdf=str(out),
        structure=[],
    )


def _fake_verify(*_a, **_k):
    return VerificationReport(
        source_pdf="test.pdf",
        score=85,
        decision="auto_fix_retry",
    )


def test_pipeline_runs_ocr_for_scanned_route(scanned_pdf, monkeypatch):
    monkeypatch.setattr("pipeline.orchestrator.triage", _fake_triage_ocr_route)
    monkeypatch.setattr("pipeline.orchestrator.run_ocr", _fake_ocr_ok)
    monkeypatch.setattr("pipeline.orchestrator.describe_images", _fake_alt_text)
    monkeypatch.setattr("pipeline.orchestrator.tag_document", _fake_tagged)
    monkeypatch.setattr("pipeline.orchestrator.verify", _fake_verify)

    state = run_pipeline(scanned_pdf)
    assert state.triage is not None
    assert state.ocr is not None
    assert state.alt_text is not None
    assert state.tagged is not None
    assert state.verification is not None


def test_pipeline_stops_on_ocr_escalation(scanned_pdf, monkeypatch):
    monkeypatch.setattr("pipeline.orchestrator.triage", _fake_triage_ocr_route)

    def _bad_ocr(*_a, **_k):
        return OCRResult(
            source_pdf="test.pdf",
            blocks=[],
            page_count=2,
            avg_confidence=0.5,
            low_confidence_page_ratio=0.5,
            escalated=True,
            escalation_reason="Low quality scan",
        )

    monkeypatch.setattr("pipeline.orchestrator.run_ocr", _bad_ocr)
    state = run_pipeline(scanned_pdf)
    assert state.ocr is not None
    assert state.ocr.escalated is True
    assert any("OCR escalated" in e for e in state.errors)


def test_pipeline_runs_full_chain_for_born_digital(born_digital_pdf, monkeypatch):
    monkeypatch.setattr("pipeline.orchestrator.triage", _fake_triage_tag_route)
    monkeypatch.setattr("pipeline.orchestrator.describe_images", _fake_alt_text)
    monkeypatch.setattr("pipeline.orchestrator.tag_document", _fake_tagged)
    monkeypatch.setattr("pipeline.orchestrator.verify", _fake_verify)

    state = run_pipeline(born_digital_pdf, use_llm=False)
    assert state.triage is not None
    assert state.ocr is None
    assert state.alt_text is not None
    assert state.tagged is not None
    assert state.verification is not None


def test_pipeline_human_review_verification_adds_error(born_digital_pdf, monkeypatch):
    monkeypatch.setattr("pipeline.orchestrator.triage", _fake_triage_tag_route)
    monkeypatch.setattr("pipeline.orchestrator.describe_images", _fake_alt_text)
    monkeypatch.setattr("pipeline.orchestrator.tag_document", _fake_tagged)

    def _low_score(*_a, **_k):
        return VerificationReport(
            source_pdf="test.pdf",
            score=55,
            decision="human_review",
            work_order_markdown="# Work Order",
        )

    monkeypatch.setattr("pipeline.orchestrator.verify", _low_score)
    state = run_pipeline(born_digital_pdf, use_llm=False)
    assert state.verification is not None
    assert any("human review" in e for e in state.errors)
