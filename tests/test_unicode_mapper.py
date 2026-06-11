"""
Unit tests for tools/unicode_mapper.py (ToUnicode CMap synthesis).

Covers the CMap serialiser, the /Encoding -> unicode table builder, the
simple-font repair pass (and its file-level wrapper), and the skip rules
of the Type0 synthesiser. All PDFs and font programs are built in-memory
(PyMuPDF / fontTools / pikepdf) — no sample files, no network, no LLM.
"""

from __future__ import annotations

import functools
from io import BytesIO

import fitz  # PyMuPDF
import pikepdf
import pytest
from pikepdf import Name

from tools.unicode_mapper import (
    _build_cmap_stream,
    _encoding_to_unicode,
    add_simple_font_tounicode,
    ensure_simple_tounicode,
    synthesize_tounicode,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _simple_fonts(pdf: pikepdf.Pdf) -> list:
    """Every /TrueType or /Type1 font dictionary in the file."""
    fonts = []
    for obj in pdf.objects:
        if not isinstance(obj, pikepdf.Dictionary):
            continue
        if str(obj.get("/Type", "")) != "/Font":
            continue
        if str(obj.get("/Subtype", "")) in ("/TrueType", "/Type1"):
            fonts.append(obj)
    return fonts


@functools.lru_cache(maxsize=1)
def _minimal_ttf() -> bytes:
    """A tiny but valid TrueType font: glyphs .notdef, A (gid 1), B (gid 2)."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    order = [".notdef", "A", "B"]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({ord("A"): "A", ord("B"): "B"})

    def box():
        pen = TTGlyphPen(None)
        pen.moveTo((0, 0))
        pen.lineTo((0, 700))
        pen.lineTo((500, 700))
        pen.lineTo((500, 0))
        pen.closePath()
        return pen.glyph()

    fb.setupGlyf({name: box() for name in order})
    fb.setupHorizontalMetrics({name: (600, 0) for name in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "UMTest", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    buf = BytesIO()
    fb.save(buf)
    return buf.getvalue()


def _make_type0_pdf(with_tounicode=False, cid2gid_stream=False):
    """In-memory pikepdf file holding one Type0/Identity-H font dict.

    Mirrors the structures glyph_recovery builds: a CIDFontType2
    descendant with an embedded /FontFile2, wrapped by the composite font.
    """
    pdf = pikepdf.new()
    descriptor = pikepdf.Dictionary(
        {
            "/Type": Name("/FontDescriptor"),
            "/FontName": Name("/UMTest-Regular"),
            "/Flags": 4,
            "/FontBBox": [0, -200, 1000, 800],
            "/ItalicAngle": 0,
            "/Ascent": 800,
            "/Descent": -200,
            "/CapHeight": 700,
            "/StemV": 80,
        }
    )
    descriptor["/FontFile2"] = pdf.make_stream(_minimal_ttf())
    descendant = pikepdf.Dictionary(
        {
            "/Type": Name("/Font"),
            "/Subtype": Name("/CIDFontType2"),
            "/BaseFont": Name("/UMTest-Regular"),
            "/FontDescriptor": descriptor,
        }
    )
    if cid2gid_stream:
        # Stream-mapped glyph IDs: char codes are NOT glyph IDs.
        descendant["/CIDToGIDMap"] = pdf.make_stream(b"\x00\x00\x00\x01\x00\x02")
    else:
        descendant["/CIDToGIDMap"] = Name("/Identity")
    font = pikepdf.Dictionary(
        {
            "/Type": Name("/Font"),
            "/Subtype": Name("/Type0"),
            "/BaseFont": Name("/UMTest-Regular"),
            "/Encoding": Name("/Identity-H"),
            "/DescendantFonts": [descendant],
        }
    )
    if with_tounicode:
        font["/ToUnicode"] = pdf.make_stream(b"% pre-existing cmap")
    font = pdf.make_indirect(font)
    return pdf, font


@pytest.fixture
def simple_text_pdf(make_pdf):
    """Born-digital page using a Base-14 font (simple /Type1, no ToUnicode)."""

    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 100), "Hello unicode mapper.",
                         fontsize=11, fontname="helv")

    return make_pdf("simple_text", builder)


# ---------------------------------------------------------------------------
# _build_cmap_stream
# ---------------------------------------------------------------------------


def test_cmap_default_two_byte_codespace():
    text = _build_cmap_stream({0x41: "A"}).decode("ascii")
    assert "1 begincodespacerange" in text
    assert "<0000> <FFFF>" in text
    assert "<0041> <0041>" in text  # code 0x41 -> U+0041 in UTF-16BE
    assert text.index("begincmap") < text.index("endcmap")
    assert "/CMapName /Adobe-Identity-UCS def" in text


def test_cmap_one_byte_codespace():
    text = _build_cmap_stream({0x41: "A"}, code_bytes=1).decode("ascii")
    assert "<00> <FF>" in text
    assert "<0000> <FFFF>" not in text
    assert "<41> <0041>" in text  # 1-byte code, still 2-byte UTF-16BE value


def test_cmap_batches_bfchar_blocks_of_100():
    mapping = {code: chr(0x4E00 + code) for code in range(150)}
    text = _build_cmap_stream(mapping).decode("ascii")
    assert "100 beginbfchar" in text
    assert "50 beginbfchar" in text
    assert text.count("beginbfchar") == 2
    assert text.count("endbfchar") == 2
    # every entry serialised exactly once
    assert text.count("> <4E") == 150


def test_cmap_non_bmp_char_uses_surrogate_pair():
    text = _build_cmap_stream({0x01: "\U0001F600"}).decode("ascii")  # 😀
    assert "<0001> <D83DDE00>" in text


def test_cmap_multi_char_ligature_value():
    text = _build_cmap_stream({0x02: "fi"}).decode("ascii")
    assert "<0002> <00660069>" in text


# ---------------------------------------------------------------------------
# _encoding_to_unicode
# ---------------------------------------------------------------------------


def test_encoding_winansi_name_maps_cp1252():
    font = pikepdf.Dictionary({"/Encoding": Name("/WinAnsiEncoding")})
    mapping = _encoding_to_unicode(font)
    assert mapping[0x41] == "A"
    assert mapping[0x80] == "€"  # Euro sign, cp1252-specific
    assert mapping[0xE9] == "é"  # é
    assert 0x81 not in mapping  # undefined in cp1252 -> skipped
    assert 0x1F not in mapping  # control range below 32 not emitted


def test_encoding_dictionary_macroman_base():
    font = pikepdf.Dictionary(
        {"/Encoding": pikepdf.Dictionary(
            {"/BaseEncoding": Name("/MacRomanEncoding")})}
    )
    mapping = _encoding_to_unicode(font)
    assert mapping[0x41] == "A"
    assert mapping[0xA5] == "•"  # bullet sits at 0xA5 in mac-roman
    assert mapping[0x8E] == "é"  # é at its mac-roman slot, not cp1252's Ž


def test_encoding_differences_override_via_agl_names():
    font = pikepdf.Dictionary(
        {
            "/Encoding": pikepdf.Dictionary(
                {
                    "/BaseEncoding": Name("/WinAnsiEncoding"),
                    # 65 -> bullet, 66 -> emdash (consecutive names), then
                    # a new start code with a uniXXXX-style name.
                    "/Differences": [65, Name("/bullet"), Name("/emdash"),
                                     200, Name("/uni0416")],
                }
            )
        }
    )
    mapping = _encoding_to_unicode(font)
    assert mapping[65] == "•"  # AGL: bullet
    assert mapping[66] == "—"  # AGL: emdash, code auto-incremented
    assert mapping[67] == "C"  # untouched cp1252 base
    assert mapping[200] == "Ж"  # uni0416 -> Ж
    assert mapping[0x80] == "€"  # base table still cp1252


def test_encoding_absent_yields_empty_mapping():
    assert _encoding_to_unicode(pikepdf.Dictionary()) == {}


# ---------------------------------------------------------------------------
# add_simple_font_tounicode / ensure_simple_tounicode
# ---------------------------------------------------------------------------


def test_simple_font_gets_tounicode(simple_text_pdf):
    with pikepdf.open(str(simple_text_pdf)) as pdf:
        eligible = [
            f for f in _simple_fonts(pdf)
            if "/Encoding" in f and "/ToUnicode" not in f
        ]
        assert eligible, "fixture must contain a simple font without ToUnicode"

        fixed = add_simple_font_tounicode(pdf)

        assert fixed == len(eligible)
        for font in eligible:
            assert "/ToUnicode" in font
            data = font["/ToUnicode"].read_bytes()
            assert b"beginbfchar" in data
            assert b"<00> <FF>" in data  # 1-byte codespace for simple fonts
            assert b"<41> <0041>" in data  # 'A' restated from the encoding


def test_simple_font_with_existing_tounicode_left_alone(simple_text_pdf):
    sentinel = b"% existing tounicode"
    with pikepdf.open(str(simple_text_pdf)) as pdf:
        fonts = _simple_fonts(pdf)
        assert fonts
        for font in fonts:
            font["/ToUnicode"] = pdf.make_stream(sentinel)

        assert add_simple_font_tounicode(pdf) == 0
        for font in fonts:
            assert font["/ToUnicode"].read_bytes() == sentinel


def test_ensure_simple_tounicode_writes_output_when_fixed(
        simple_text_pdf, tmp_path):
    output = tmp_path / "repaired.pdf"
    fixed = ensure_simple_tounicode(simple_text_pdf, output)
    assert fixed > 0
    assert output.exists()
    with pikepdf.open(str(output)) as pdf:
        assert all("/ToUnicode" in f for f in _simple_fonts(pdf))


def test_ensure_simple_tounicode_skips_output_when_nothing_to_fix(
        simple_text_pdf, tmp_path):
    repaired = tmp_path / "repaired.pdf"
    assert ensure_simple_tounicode(simple_text_pdf, repaired) > 0

    untouched = tmp_path / "untouched.pdf"
    assert ensure_simple_tounicode(repaired, untouched) == 0
    assert not untouched.exists()


# ---------------------------------------------------------------------------
# synthesize_tounicode (Type0) — positive control + skip rules
# ---------------------------------------------------------------------------


def test_synthesize_adds_tounicode_to_eligible_type0():
    pdf, font = _make_type0_pdf()
    assert synthesize_tounicode(pdf) == 1
    assert "/ToUnicode" in font
    data = font["/ToUnicode"].read_bytes()
    # glyph order .notdef/A/B: under Identity-H gid == code
    assert b"<0001> <0041>" in data
    assert b"<0002> <0042>" in data
    assert b"<0000> <FFFF>" in data


def test_synthesize_treats_absent_cid2gid_as_identity():
    pdf, font = _make_type0_pdf()
    del font["/DescendantFonts"][0]["/CIDToGIDMap"]
    assert synthesize_tounicode(pdf) == 1
    assert "/ToUnicode" in font


def test_synthesize_skips_font_with_existing_tounicode():
    pdf, font = _make_type0_pdf(with_tounicode=True)
    assert synthesize_tounicode(pdf) == 0
    assert font["/ToUnicode"].read_bytes() == b"% pre-existing cmap"


def test_synthesize_skips_stream_cid2gidmap():
    pdf, font = _make_type0_pdf(cid2gid_stream=True)
    assert synthesize_tounicode(pdf) == 0
    assert "/ToUnicode" not in font
