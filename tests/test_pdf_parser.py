"""
Tests for the PyMuPDF feature extractors in `tools.pdf_parser`.
"""

from __future__ import annotations

from tools.pdf_parser import (
    detect_columns,
    extract_features,
    has_acroform,
    has_text_layer,
    image_area_ratio,
    scan_confidence,
    text_layer_ratio,
)


def test_born_digital_pdf_has_text_layer(born_digital_pdf):
    assert has_text_layer(born_digital_pdf) is True
    assert text_layer_ratio(born_digital_pdf) > 0.05


def test_scanned_pdf_has_no_text_layer(scanned_pdf):
    assert has_text_layer(scanned_pdf) is False
    assert text_layer_ratio(scanned_pdf) < 0.05


def test_scanned_pdf_has_high_image_coverage(scanned_pdf):
    ratio, count = image_area_ratio(scanned_pdf)
    assert ratio > 0.6
    assert count >= 1


def test_born_digital_pdf_has_low_image_coverage(born_digital_pdf):
    ratio, _count = image_area_ratio(born_digital_pdf)
    assert ratio < 0.3


def test_form_pdf_is_detected_as_form(form_pdf):
    assert has_acroform(form_pdf) is True


def test_born_digital_pdf_is_not_a_form(born_digital_pdf):
    assert has_acroform(born_digital_pdf) is False


def test_two_column_pdf_is_detected_as_two_columns(two_column_pdf):
    columns = detect_columns(two_column_pdf)
    assert columns >= 2


def test_born_digital_single_column(born_digital_pdf):
    columns = detect_columns(born_digital_pdf)
    assert columns == 1


def test_extract_features_returns_full_snapshot(born_digital_pdf):
    feats = extract_features(born_digital_pdf)
    assert feats.page_count == 3
    assert feats.sampled_pages == 3
    assert feats.has_text_layer is True
    assert feats.text_layer_ratio > 0.05
    assert feats.image_area_ratio < 0.3
    assert feats.has_acroform is False
    assert feats.scan_confidence < 0.4
    assert feats.column_count == 1


def test_extract_features_for_scan(scanned_pdf):
    feats = extract_features(scanned_pdf)
    assert feats.has_text_layer is False
    assert feats.image_area_ratio > 0.6
    assert feats.scan_confidence >= 0.85


def test_empty_pdf_does_not_crash(empty_pdf):
    feats = extract_features(empty_pdf)
    assert feats.page_count == 1
    # No text and no images -> still gets a scan-like score from the
    # "no text layer" signal. That's fine; the triage agent handles it.
    assert 0.0 <= feats.scan_confidence <= 1.0


def test_scan_confidence_pure_function():
    """Direct unit test of the scoring function."""
    assert scan_confidence(text_ratio=0.0, img_ratio=1.0, text_layer=False) >= 0.85
    assert scan_confidence(text_ratio=2.0, img_ratio=0.0, text_layer=True) == 0.0
    assert 0.0 <= scan_confidence(0.5, 0.5, True) <= 1.0
