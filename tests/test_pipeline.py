"""
Tests for pipeline orchestrator (Week 2: triage + OCR).
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from models.schemas import DocType, OCRResult, RouteTo, TriageResult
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


def _fake_ocr_ok(*_a, **_k):
    return OCRResult(
        source_pdf="test.pdf",
        blocks=[],
        page_count=1,
        avg_confidence=0.95,
        low_confidence_page_ratio=0.0,
        escalated=False,
    )


def test_pipeline_runs_ocr_for_scanned_route(scanned_pdf, monkeypatch):
    monkeypatch.setattr("pipeline.orchestrator.triage", _fake_triage_ocr_route)
    monkeypatch.setattr("pipeline.orchestrator.run_ocr", _fake_ocr_ok)

    state = run_pipeline(scanned_pdf)
    assert state.triage is not None
    assert state.ocr is not None
    assert state.ocr.escalated is False
    assert not state.errors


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


def test_pipeline_skips_ocr_for_born_digital(born_digital_pdf):
    state = run_pipeline(born_digital_pdf, use_llm=False)
    assert state.triage is not None
    assert state.triage.route_to == RouteTo.TAG_PIPELINE.value
    assert state.ocr is None
