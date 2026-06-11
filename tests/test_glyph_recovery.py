"""
Offline tests for tools/glyph_recovery.py — the glyph-ID-cipher Unicode
recovery module.

Everything here is deterministic and network-free:

* the LLM client is monkeypatched to raise if anything ever calls it;
* font-metric tests use the openly-licensed Carlito reference fonts from
  ORACLE_FONT_DIR (.env) and skip when they are absent;
* the system word list is replaced with tiny fixed vocabularies.
"""

from __future__ import annotations

import os
from pathlib import Path

import pikepdf
import pytest
from dotenv import load_dotenv
from pikepdf import Name

from tools import glyph_recovery as gr

load_dotenv()  # ORACLE_FONT_DIR may live in .env rather than the shell

_ORACLE_DIR = os.getenv("ORACLE_FONT_DIR", "").strip()
_CARLITO_ITALIC = (
    Path(_ORACLE_DIR) / "Carlito-Italic.ttf" if _ORACLE_DIR else None
)

needs_carlito = pytest.mark.skipif(
    _CARLITO_ITALIC is None or not _CARLITO_ITALIC.is_file(),
    reason="Carlito reference fonts not present in ORACLE_FONT_DIR",
)


@pytest.fixture(autouse=True)
def _no_llm_calls(monkeypatch):
    """Hard guarantee: no test in this module may reach the LLM."""

    def _fail(*args, **kwargs):
        raise AssertionError(
            "tools.llm_client.complete must not be called in offline tests"
        )

    monkeypatch.setattr("tools.llm_client.complete", _fail)


def _type0_font(base_font, w_array=None, font_descriptor=None):
    """A minimal Type0 font dictionary as pikepdf objects."""
    descendant = pikepdf.Dictionary(
        Type=Name("/Font"),
        Subtype=Name("/CIDFontType2"),
    )
    if w_array is not None:
        descendant["/W"] = w_array
    if font_descriptor is not None:
        descendant["/FontDescriptor"] = font_descriptor
    return pikepdf.Dictionary(
        Type=Name("/Font"),
        Subtype=Name("/Type0"),
        Encoding=Name("/Identity-H"),
        BaseFont=Name("/" + base_font),
        DescendantFonts=pikepdf.Array([descendant]),
    )


# ---------------------------------------------------------------------------
# _style_key
# ---------------------------------------------------------------------------


def test_style_key_subset_prefix_and_comma_style():
    assert gr._style_key("TLSGDC+Calibri,BoldItalic") == (
        "calibri", "bolditalic")


def test_style_key_hyphen_style():
    assert gr._style_key("Cambria-Bold") == ("cambria", "bold")


def test_style_key_plain_family():
    assert gr._style_key("Calibri") == ("calibri", "")


def test_style_key_strips_leading_slash():
    # Callers pass str(Name), which carries the leading slash.
    assert gr._style_key("/AAAAAA+Calibri,Italic") == ("calibri", "italic")


# ---------------------------------------------------------------------------
# _code_widths
# ---------------------------------------------------------------------------


def test_code_widths_first_followed_by_array():
    font = _type0_font(
        "Calibri",
        w_array=pikepdf.Array([10, pikepdf.Array([500, 600, 700])]),
    )
    assert gr._code_widths(font) == {10: 500.0, 11: 600.0, 12: 700.0}


def test_code_widths_first_last_single_width():
    font = _type0_font("Calibri", w_array=pikepdf.Array([100, 102, 250]))
    assert gr._code_widths(font) == {100: 250.0, 101: 250.0, 102: 250.0}


def test_code_widths_mixed_formats():
    font = _type0_font(
        "Calibri",
        w_array=pikepdf.Array(
            [10, pikepdf.Array([500, 600]), 100, 102, 250]
        ),
    )
    assert gr._code_widths(font) == {
        10: 500.0, 11: 600.0, 100: 250.0, 101: 250.0, 102: 250.0,
    }


def test_code_widths_missing_w_array_is_empty():
    font = _type0_font("Calibri")
    assert gr._code_widths(font) == {}


# ---------------------------------------------------------------------------
# _plausible
# ---------------------------------------------------------------------------


def test_plausible_accepts_normal_prose():
    assert gr._plausible("Final Programmatic EIS") is True


def test_plausible_rejects_gibberish_codepoints():
    assert gr._plausible('ﬁ"Ш℅') is False


def test_plausible_rejects_vowel_free_letter_soup():
    assert gr._plausible("bcd fgh jklmn pqrst vwxz") is False


def test_plausible_rejects_empty_and_whitespace():
    assert gr._plausible("") is False
    assert gr._plausible("   ") is False


# ---------------------------------------------------------------------------
# _build_cmap_stream + _parse_tounicode round-trip
# ---------------------------------------------------------------------------


def test_cmap_round_trip_preserves_mapping():
    mapping = {i: chr(ord("A") + (i % 26)) for i in range(3, 153)}
    mapping[1] = " "
    mapping[2] = "fi"      # ligature expansion: multi-char target
    mapping[200] = "ﬁ"     # single non-ASCII char
    mapping[201] = "𝄞"     # non-BMP char (UTF-16 surrogate pair)
    data = gr._build_cmap_stream(mapping)
    assert gr._parse_tounicode(data) == mapping


def test_parse_tounicode_bfrange_plain_and_array_forms():
    data = (
        b"2 beginbfrange\n"
        b"<0041> <0043> <0061>\n"
        b"<0050> <0051> [<0058> <00590059>]\n"
        b"endbfrange\n"
    )
    assert gr._parse_tounicode(data) == {
        0x41: "a", 0x42: "b", 0x43: "c",
        0x50: "X", 0x51: "YY",
    }


def test_parse_tounicode_bfchar():
    data = (
        b"2 beginbfchar\n"
        b"<0026> <0046>\n"
        b"<015D> <0069>\n"
        b"endbfchar\n"
    )
    assert gr._parse_tounicode(data) == {0x26: "F", 0x15D: "i"}


# ---------------------------------------------------------------------------
# _dictionary_matches
# ---------------------------------------------------------------------------


def test_dictionary_matches_unique_word(monkeypatch):
    monkeypatch.setattr(gr, "_wordlist_cache", {"words": ["canal", "final"]})
    codes = [1, 2, 3, 4, 5]
    candidates = {1: "Ff", 2: "i", 3: "n", 4: "a", 5: "l"}
    assert gr._dictionary_matches(codes, candidates) == ["final"]


def test_dictionary_matches_trailing_space_variant(monkeypatch):
    monkeypatch.setattr(gr, "_wordlist_cache", {"words": ["final"]})
    codes = [1, 2, 3, 4, 5, 6]
    candidates = {1: "Ff", 2: "i", 3: "n", 4: "a", 5: "l", 6: "e "}
    # No 6-letter word exists, but the last code admits a space, so the
    # 5-letter word + trailing space form must be offered.
    assert gr._dictionary_matches(codes, candidates) == ["final "]


def test_dictionary_matches_positions_without_candidates_are_wildcards(
    monkeypatch,
):
    monkeypatch.setattr(gr, "_wordlist_cache", {"words": ["canal", "final"]})
    codes = [1, 2, 3, 4, 5]
    candidates = {3: "n"}  # both words have 'n' at index 2
    matches = gr._dictionary_matches(codes, candidates)
    assert set(matches) == {"canal", "final"}


# ---------------------------------------------------------------------------
# _cipher_group
# ---------------------------------------------------------------------------


def test_unembedded_same_family_fonts_share_group():
    fd = pikepdf.Dictionary(Flags=32)  # descriptor without any FontFile
    bold = _type0_font("AAAAAA+Calibri,Bold", font_descriptor=fd)
    italic = _type0_font(
        "BBBBBB+Calibri,Italic", font_descriptor=pikepdf.Dictionary(Flags=96)
    )
    assert gr._cipher_group(bold, (1, 0)) == ("family", "calibri")
    assert gr._cipher_group(italic, (2, 0)) == ("family", "calibri")
    assert gr._cipher_group(bold, (1, 0)) == gr._cipher_group(italic, (2, 0))


def test_embedded_fonts_get_per_object_groups():
    fd1 = pikepdf.Dictionary(
        Flags=32, FontFile2=pikepdf.String("glyph program")
    )
    fd2 = pikepdf.Dictionary(
        Flags=32, FontFile2=pikepdf.String("glyph program")
    )
    f1 = _type0_font("AAAAAA+Calibri", font_descriptor=fd1)
    f2 = _type0_font("BBBBBB+Calibri", font_descriptor=fd2)
    assert gr._cipher_group(f1, (3, 0)) == ("obj", (3, 0))
    assert gr._cipher_group(f2, (4, 0)) == ("obj", (4, 0))
    assert gr._cipher_group(f1, (3, 0)) != gr._cipher_group(f2, (4, 0))


def test_malformed_font_falls_back_to_per_object_group():
    # No /DescendantFonts at all: the embedded check raises internally
    # and the font must be isolated rather than merged into a family.
    font = pikepdf.Dictionary(
        Type=Name("/Font"), Subtype=Name("/Type0"),
        BaseFont=Name("/Calibri"),
    )
    assert gr._cipher_group(font, (5, 0)) == ("obj", (5, 0))


# ---------------------------------------------------------------------------
# _verify_with_metrics — the Canal-for-Final regression
# ---------------------------------------------------------------------------

_FINAL_CODES = [38, 349, 374, 258, 367]  # F i n a l


def _carlito_italic_font(monkeypatch):
    """Type0 font whose /W widths are Carlito-Italic's for 'Final'."""
    monkeypatch.setattr(gr, "_FONT_DIRS", [])
    monkeypatch.setenv("ORACLE_FONT_DIR", _ORACLE_DIR)
    table = gr._char_width_table(_CARLITO_ITALIC)
    assert table, "reference width table must not be empty"
    w_items = []
    for code, char in zip(_FINAL_CODES, "Final"):
        w_items.append(code)
        w_items.append(pikepdf.Array([table[char]]))
    return _type0_font("AAAAAA+Calibri,Italic", w_array=pikepdf.Array(w_items))


@needs_carlito
def test_verify_with_metrics_rejects_canal_for_final(monkeypatch):
    # Regression: a cipher-consistent but wrong reading ('Canal') must be
    # caught because the stored advance widths are those of 'Final'.
    font = _carlito_italic_font(monkeypatch)
    canal = dict(zip(_FINAL_CODES, "Canal"))
    assert gr._verify_with_metrics(font, canal) is False


@needs_carlito
def test_verify_with_metrics_accepts_final(monkeypatch):
    font = _carlito_italic_font(monkeypatch)
    final = dict(zip(_FINAL_CODES, "Final"))
    assert gr._verify_with_metrics(font, final) is True


def test_verify_with_metrics_inconclusive_without_reference(monkeypatch):
    monkeypatch.setattr(gr, "_FONT_DIRS", [])
    monkeypatch.setenv("ORACLE_FONT_DIR", "")
    font = _type0_font(
        "Zapfino", w_array=pikepdf.Array([38, pikepdf.Array([500])])
    )
    assert gr._verify_with_metrics(font, {38: "F"}) is None


# ---------------------------------------------------------------------------
# _solve_with_llm with allow_llm=False (deterministic pre-solve only)
# ---------------------------------------------------------------------------

_SOLVE_CODES = [10, 20, 30, 40, 50]  # f i n a l


def _presolve_fixture(monkeypatch, candidates, words):
    """Common monkeypatching for the deterministic pre-solver."""
    monkeypatch.setattr(gr, "_wordlist_cache", {"words": sorted(words)})
    monkeypatch.setattr(
        gr,
        "_candidates_for_codes",
        lambda font_obj, codes: {
            c: candidates[c] for c in codes if c in candidates
        },
    )
    monkeypatch.setattr(
        gr, "_verify_with_metrics", lambda font_obj, mapping: True
    )
    fd = pikepdf.Dictionary(Flags=32)  # unembedded -> family cipher group
    font = _type0_font("Calibri", font_descriptor=fd)
    return font


def test_solve_without_llm_unique_match_propagates(
    born_digital_pdf, monkeypatch
):
    candidates = {10: "f", 20: "i", 30: "n", 40: "a", 50: "l"}
    font = _presolve_fixture(monkeypatch, candidates, ["final"])
    key = (7, 0)
    runs = [
        gr._Run(page=0, x=72.0, y_top=100.0, codes=list(_SOLVE_CODES)),
        # second run is solvable only by vote propagation from the first
        gr._Run(page=0, x=72.0, y_top=130.0, codes=[40, 50]),
    ]
    result = gr._solve_with_llm(
        Path(born_digital_pdf), {key: runs}, {key: font}, allow_llm=False
    )
    assert result == {
        key: {10: "f", 20: "i", 30: "n", 40: "a", 50: "l"}
    }


def test_solve_without_llm_ambiguous_match_returns_nothing(
    born_digital_pdf, monkeypatch
):
    # Two dictionary words fit the width candidates; with the LLM
    # disabled the ambiguity must NOT be guessed away.
    candidates = {10: "fc", 20: "ia", 30: "n", 40: "a", 50: "l"}
    font = _presolve_fixture(monkeypatch, candidates, ["canal", "final"])
    key = (7, 0)
    runs = [gr._Run(page=0, x=72.0, y_top=100.0, codes=list(_SOLVE_CODES))]
    result = gr._solve_with_llm(
        Path(born_digital_pdf), {key: runs}, {key: font}, allow_llm=False
    )
    assert result == {}


# ---------------------------------------------------------------------------
# recover_missing_unicode on a healthy document
# ---------------------------------------------------------------------------


def test_recover_on_pdf_without_broken_fonts_writes_nothing(
    born_digital_pdf, tmp_path
):
    output = tmp_path / "recovered.pdf"
    report = gr.recover_missing_unicode(born_digital_pdf, output)
    assert report.fonts_found == 0
    assert report.fonts_fixed == 0
    assert report.methods == {}
    assert report.unresolved == []
    assert not output.exists()
