"""
Tests for `agents.triage_agent.triage`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agents import triage_agent
from agents.triage_agent import triage
from models.schemas import DocType, RouteTo


# ---------------------------------------------------------------------------
# Heuristic-only paths (no Gemini key)
# ---------------------------------------------------------------------------


def test_triage_born_digital(born_digital_pdf):
    result = triage(born_digital_pdf, use_llm=False)
    assert result.doc_type == DocType.BORN_DIGITAL.value
    assert result.route_to == RouteTo.TAG_PIPELINE.value
    assert result.escalation_reason is None
    assert result.used_llm_verifier is False
    assert 1 <= result.complexity_score <= 5
    assert result.page_count == 3


def test_triage_scanned_image(scanned_pdf):
    result = triage(scanned_pdf, use_llm=False)
    assert result.doc_type == DocType.SCANNED_IMAGE.value
    assert result.route_to == RouteTo.OCR_PIPELINE.value
    assert result.has_images is True
    assert result.scan_confidence >= 0.85


def test_triage_form(form_pdf):
    result = triage(form_pdf, use_llm=False)
    assert result.doc_type == DocType.FORM.value
    assert result.route_to == RouteTo.FORM_PIPELINE.value


def test_triage_multi_column_is_complex(two_column_pdf):
    result = triage(two_column_pdf, use_llm=False)
    assert result.is_multi_column is True
    assert result.doc_type == DocType.COMPLEX.value
    assert result.route_to == RouteTo.TAG_PIPELINE.value
    assert result.complexity_score >= 4


def test_triage_estimated_time_is_human_readable(born_digital_pdf):
    result = triage(born_digital_pdf, use_llm=False)
    assert any(ch.isdigit() for ch in result.estimated_processing_time)
    assert result.estimated_processing_time[-1] in {"s", "m"}


def test_triage_raises_for_missing_file(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        triage(tmp_path / "does_not_exist.pdf", use_llm=False)


# ---------------------------------------------------------------------------
# JSON shape matches the project brief exactly
# ---------------------------------------------------------------------------


REQUIRED_BRIEF_KEYS = {
    "doc_type",
    "complexity_score",
    "has_tables",
    "has_images",
    "is_multi_column",
    "estimated_processing_time",
    "route_to",
    "escalation_reason",
}


def test_triage_result_has_all_brief_keys(born_digital_pdf):
    result = triage(born_digital_pdf, use_llm=False)
    payload = result.model_dump()
    missing = REQUIRED_BRIEF_KEYS - set(payload.keys())
    assert not missing, f"missing keys from brief: {missing}"


def test_triage_result_json_roundtrip(born_digital_pdf):
    import json
    result = triage(born_digital_pdf, use_llm=False)
    parsed = json.loads(result.model_dump_json())
    assert parsed["doc_type"] in {dt.value for dt in DocType}
    assert parsed["route_to"] in {rt.value for rt in RouteTo}


# ---------------------------------------------------------------------------
# Gemini verifier path (mocked — no real API calls)
# ---------------------------------------------------------------------------


def test_use_llm_false_skips_verifier_even_if_key_present(
    born_digital_pdf, monkeypatch
):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    called = {"n": 0}

    def _spy(*_a, **_kw):
        called["n"] += 1
        return None

    monkeypatch.setattr(triage_agent, "_verify_with_llm", _spy)
    result = triage(born_digital_pdf, use_llm=False)
    assert called["n"] == 0
    assert result.used_llm_verifier is False


def test_llm_verifier_runs_in_ambiguous_band(
    monkeypatch, born_digital_pdf
):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(triage_agent.llm_client, "is_available", lambda: True)

    from tools.pdf_parser import PdfFeatures

    fake_feats = PdfFeatures(
        page_count=2,
        sampled_pages=2,
        has_text_layer=False,
        text_layer_ratio=0.01,
        image_area_ratio=0.55,
        image_count=2,
        has_acroform=False,
        has_tables=False,
        is_multi_column=False,
        column_count=1,
        scan_confidence=0.6,
        rotation_detected=False,
    )
    monkeypatch.setattr(triage_agent, "extract_features", lambda *a, **k: fake_feats)

    calls = {"n": 0}

    def _fake_verify(*_a, **_kw):
        calls["n"] += 1
        return (DocType.SCANNED_IMAGE, RouteTo.OCR_PIPELINE, "scan confirmed")

    monkeypatch.setattr(triage_agent, "_verify_with_llm", _fake_verify)

    result = triage(born_digital_pdf, use_llm=True)
    assert calls["n"] == 1
    assert result.used_llm_verifier is True
    assert result.doc_type == DocType.SCANNED_IMAGE.value
    assert result.route_to == RouteTo.OCR_PIPELINE.value
    assert result.escalation_reason is None


def test_no_key_means_no_network_call(born_digital_pdf, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(triage_agent.llm_client, "is_available", lambda: False)

    def _exploder(*_a, **_kw):
        raise AssertionError("Gemini should not be called without a key")

    monkeypatch.setattr(triage_agent, "_verify_with_llm", _exploder)
    triage(born_digital_pdf, use_llm=True)
